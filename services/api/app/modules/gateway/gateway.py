"""The LLM gateway: the one place every model call goes through.

For each call it decides which model to use and what happens when that model fails, and it
enforces the limits that keep a shared free tier usable for every tenant:

- **Routing and fallback.** A route is an ordered list of models. A model that is rate-limited
  or down is skipped and the next one is tried. For a streamed answer this is only possible
  until the first word has been sent.
- **Circuit breaker.** A model that failed several times in a row is not tried again until a
  cooldown has passed, so a dead provider does not add its timeout to every request.
- **Admission.** Before a user's request starts: a per-user rate limit (requests per minute)
  and a per-tenant daily token budget. Both answer 429 with ``Retry-After``.
- **Cache.** A deterministic request (temperature 0) that was answered before, for the same
  tenant, is answered from the cache. The tenant is part of the key, so a cached reply can
  never cross tenants.
- **Metering.** Every call is written to ``llm_usage``: tenant, user, purpose, model, tokens,
  latency and outcome. ``GET /v1/usage`` reports it. An answer the client stopped reading
  is metered too, with estimated tokens.

The reasons are in docs/adr/0012.
"""

import asyncio
import contextlib
import hashlib
import json
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import anyio
import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import tenant_session
from app.modules.gateway.chat import ChatModel, ChatRequest, ChatResult, ModelError, ToolCall
from app.modules.gateway.counters import CounterStore, CounterStoreUnavailableError
from app.modules.gateway.models import LlmUsage
from app.modules.llm.answers import (
    AnswerEvent,
    AnswerGenerationError,
    AnswerGenerator,
    Finished,
    Passage,
    TextDelta,
)

log = structlog.get_logger(__name__)

# How long metering a streamed answer may take. The write is shielded from cancellation (a
# client that leaves), and this bounds it, so a slow database cannot hold a dead request open.
METER_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class CallContext:
    tenant_id: UUID
    subject: str | None
    # What the call is for: answer, rewrite, sql, agent, judge. Reported in /v1/usage.
    purpose: str

    def for_purpose(self, purpose: str) -> "CallContext":
        return CallContext(self.tenant_id, self.subject, purpose)


class GatewayLimitError(Exception):
    """The request is refused by a limit. The message is safe to show to the user."""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = max(1, retry_after)


class RateLimitedError(GatewayLimitError):
    pass


class BudgetExceededError(GatewayLimitError):
    pass


class CircuitBreaker:
    def __init__(
        self,
        failures: int,
        cooldown_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold = failures
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    def available(self, name: str) -> bool:
        return self._open_until.get(name, 0.0) <= self._clock()

    def success(self, name: str) -> None:
        self._failures.pop(name, None)
        self._open_until.pop(name, None)

    def failure(self, name: str) -> None:
        count = self._failures.get(name, 0) + 1
        self._failures[name] = count
        if count >= self._threshold:
            self._open_until[name] = self._clock() + self._cooldown
            self._failures[name] = 0
            log.warning("gateway.breaker_open", model=name, cooldown=self._cooldown)


class UsageRecorder:
    """Writes ``llm_usage`` rows, each in its own short transaction.

    Its own transaction, not the request's: a failed answer must still be metered, and the
    request's transaction may already be closed while an answer is streaming.
    """

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def record(
        self,
        ctx: CallContext,
        *,
        model: str,
        status: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        latency_ms: int = 0,
    ) -> None:
        try:
            async with tenant_session(self._sessionmaker, ctx.tenant_id) as session:
                session.add(
                    LlmUsage(
                        tenant_id=ctx.tenant_id,
                        subject=ctx.subject,
                        purpose=ctx.purpose,
                        model=model[:120],
                        status=status,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        latency_ms=latency_ms,
                    )
                )
        except Exception:
            # Metering must never break the request it measures.
            log.exception("gateway.usage_write_failed")

    async def tokens_today(self, tenant_id: UUID) -> int:
        start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        async with tenant_session(self._sessionmaker, tenant_id) as session:
            total = await session.scalar(
                select(
                    func.coalesce(func.sum(LlmUsage.input_tokens + LlmUsage.output_tokens), 0)
                ).where(LlmUsage.created_at >= start)
            )
        return int(total or 0)


NamedAnswerGenerator = tuple[str, AnswerGenerator]


class Gateway:
    def __init__(
        self,
        *,
        settings: Settings,
        counters: CounterStore,
        usage: UsageRecorder,
        routes: Mapping[str, Sequence[ChatModel]],
        answer_chain: Sequence[NamedAnswerGenerator],
        breaker: CircuitBreaker | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._counters = counters
        self._usage = usage
        self._routes = {name: list(models) for name, models in routes.items()}
        self._answer_chain = list(answer_chain)
        self._breaker = breaker or CircuitBreaker(
            settings.gateway_breaker_failures, settings.gateway_breaker_cooldown_seconds
        )
        self._now = clock

    @property
    def answers_enabled(self) -> bool:
        return bool(self._answer_chain)

    @property
    def chat_enabled(self) -> bool:
        return bool(self._routes.get("default"))

    @property
    def models(self) -> dict[str, list[str]]:
        routes = {name: [m.name for m in models] for name, models in self._routes.items()}
        return {"answer": [name for name, _ in self._answer_chain], **routes}

    # ---- Admission ----------------------------------------------------------------------

    async def admit(self, ctx: CallContext) -> None:
        """Check the user's rate limit and the tenant's budget before a request starts."""
        now = self._now()
        await self._check_rate(ctx, "rate", self._settings.gateway_user_requests_per_minute, now)
        await self._check_budget(ctx.tenant_id, now)

    async def admit_search(self, ctx: CallContext) -> None:
        """The per-user rate limit for searches.

        No model is called, but each search costs an embedding and, when configured, a
        rerank. Searches have their own count, so searching does not use up a user's
        questions. There is no token budget: ``llm_usage`` does not meter embedding tokens,
        and the rate limit already bounds them.
        """
        now = self._now()
        await self._check_rate(
            ctx, "search", self._settings.gateway_search_requests_per_minute, now
        )

    async def _check_rate(self, ctx: CallContext, kind: str, limit: int, now: datetime) -> None:
        if limit <= 0 or not ctx.subject:
            return
        minute = int(now.timestamp() // 60)
        key = f"{kind}:{ctx.tenant_id}:{_digest(ctx.subject)}:{minute}"
        try:
            count = await self._counters.incr(key, 1, 90)
        except CounterStoreUnavailableError:
            log.warning("gateway.rate_limit_unchecked", kind=kind)
            return
        if count > limit:
            raise RateLimitedError(
                "Too many requests. Wait a moment and try again.", 60 - now.second
            )

    async def _check_budget(self, tenant_id: UUID, now: datetime) -> None:
        budget = self._settings.gateway_daily_token_budget
        if budget <= 0:
            return
        key = _budget_key(tenant_id, now)
        try:
            used = await self._seeded_budget(tenant_id, key)
        except CounterStoreUnavailableError:
            used = await self._usage.tokens_today(tenant_id)
        if used >= budget:
            midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            raise BudgetExceededError(
                "Your organization has used its AI budget for today.",
                int((midnight - now).total_seconds()),
            )

    async def _seeded_budget(self, tenant_id: UUID, key: str) -> int:
        """Today's count for the tenant. If the store has none (the first call today, or the
        store was restarted or flushed), it starts from what the database has recorded."""
        used = await self._counters.get(key)
        if used is None:
            await self._counters.set_if_missing(
                key, await self._usage.tokens_today(tenant_id), BUDGET_TTL_SECONDS
            )
            used = await self._counters.get(key) or 0
        return used

    async def _spend(self, ctx: CallContext, tokens: int) -> None:
        """Count tokens against the budget.

        Called before the call's usage row is written, so a seed read from the database here
        does not already include these tokens.
        """
        if tokens <= 0 or self._settings.gateway_daily_token_budget <= 0:
            return
        key = _budget_key(ctx.tenant_id, self._now())
        try:
            # Seed first: an ``incr`` on a missing key would start the day from zero and
            # forget what the database has already recorded.
            await self._seeded_budget(ctx.tenant_id, key)
            await self._counters.incr(key, tokens, BUDGET_TTL_SECONDS)
        except CounterStoreUnavailableError:
            pass  # the usage row is the record; the next check reads it from the database
        except Exception:
            # Budget accounting must never fail a call that has already succeeded.
            log.exception("gateway.spend_failed")

    # ---- Completion ---------------------------------------------------------------------

    async def complete(
        self, ctx: CallContext, request: ChatRequest, *, route: str = "default", cache: bool = True
    ) -> ChatResult:
        models = self._routes.get(route) or self._routes.get("default") or []
        if not models:
            raise ModelError(
                "No chat model is configured (set ATLAS_GROQ_API_KEY)", retryable=False
            )

        cache_key = None
        if cache and request.temperature == 0:
            cache_key = _cache_key(ctx.tenant_id, route, [m.name for m in models], request)
            cached = await self._cache_get(cache_key)
            if cached is not None:
                await self._usage.record(ctx, model=cached.model, status="cached")
                return cached

        last: ModelError | None = None
        for model in models:
            if not self._breaker.available(model.name):
                continue
            started = time.perf_counter()
            try:
                result = await model.complete(request)
            except ModelError as exc:
                latency = _ms(started)
                await self._usage.record(ctx, model=model.name, status="error", latency_ms=latency)
                if not exc.retryable:
                    raise
                self._breaker.failure(model.name)
                last = exc
                log.warning("gateway.fallback", model=model.name, error=str(exc))
                continue
            self._breaker.success(model.name)
            await self._spend(ctx, result.input_tokens + result.output_tokens)
            await self._usage.record(
                ctx,
                model=model.name,
                status="ok",
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                latency_ms=_ms(started),
            )
            # Not cached: a reply cut off at the token limit, and a fallback model's reply
            # (the main model should answer again once it is back).
            if cache_key is not None and result.finish_reason != "length" and model is models[0]:
                await self._cache_set(cache_key, result)
            return result
        raise last or ModelError("Every model on this route is cooling down", retryable=True)

    async def _cache_get(self, key: str) -> ChatResult | None:
        try:
            raw = await self._counters.get_text(key)
        except CounterStoreUnavailableError:
            return None
        if raw is None:
            return None
        data = json.loads(raw)
        return ChatResult(
            content=data["content"],
            model=data["model"],
            input_tokens=0,
            output_tokens=0,
            finish_reason=data.get("finish_reason"),
            tool_calls=tuple(ToolCall(**c) for c in data.get("tool_calls", [])),
        )

    async def _cache_set(self, key: str, result: ChatResult) -> None:
        value = json.dumps(
            {
                "content": result.content,
                "model": result.model,
                "finish_reason": result.finish_reason,
                "tool_calls": [
                    {"id": c.id, "name": c.name, "arguments": c.arguments}
                    for c in result.tool_calls
                ],
            }
        )
        with contextlib.suppress(CounterStoreUnavailableError):
            await self._counters.set_text(key, value, self._settings.gateway_cache_ttl_seconds)

    async def aclose(self) -> None:
        """Close what the answer generators own (the Claude SDK client). Call on shutdown."""
        for name, generator in self._answer_chain:
            close = getattr(generator, "aclose", None)
            if close is None:
                continue
            try:
                await close()
            except Exception:
                log.exception("gateway.close_failed", model=name)

    # ---- Streamed answers ---------------------------------------------------------------

    def answers(self, ctx: CallContext) -> AnswerGenerator | None:
        """An answer generator for one request: metered, with fallback before the first word."""
        if not self._answer_chain:
            return None
        return _GatewayAnswers(self, ctx)


class _GatewayAnswers:
    def __init__(self, gateway: Gateway, ctx: CallContext) -> None:
        self._gateway = gateway
        self._ctx = ctx

    async def stream_answer(
        self, question: str, passages: Sequence[Passage]
    ) -> AsyncIterator[AnswerEvent]:
        gateway, ctx = self._gateway, self._ctx
        prompt_chars = len(question) + sum(len(p.title) + len(p.text) for p in passages)
        last: AnswerGenerationError | None = None
        for name, generator in gateway._answer_chain:
            if not gateway._breaker.available(name):
                continue
            started = time.perf_counter()
            produced = False
            metered = False
            streamed_chars = 0
            try:
                async for event in generator.stream_answer(question, passages):
                    produced = True
                    if isinstance(event, TextDelta):
                        streamed_chars += len(event.text)
                    elif isinstance(event, Finished):
                        metered = True
                        gateway._breaker.success(name)
                        await self._meter(
                            name,
                            "ok",
                            input_tokens=event.input_tokens,
                            output_tokens=event.output_tokens,
                            latency_ms=_ms(started),
                        )
                    yield event
                return
            except AnswerGenerationError as exc:
                if exc.retryable:
                    gateway._breaker.failure(name)
                await gateway._usage.record(
                    ctx, model=name, status="error", latency_ms=_ms(started)
                )
                if produced or not exc.retryable:
                    # Words were already sent, so another model cannot take over; or the
                    # request itself was refused, and every model would refuse it too.
                    raise
                last = exc
                log.warning("gateway.answer_fallback", model=name, error=str(exc))
            except (asyncio.CancelledError, GeneratorExit):
                # The client went away (or the server is stopping) while the model was still
                # writing. The provider has used the tokens all the same: meter an estimate.
                if not metered:
                    await self._meter(
                        name,
                        "cancelled",
                        input_tokens=_estimate_tokens(prompt_chars),
                        output_tokens=_estimate_tokens(streamed_chars),
                        latency_ms=_ms(started),
                    )
                raise
        raise last or AnswerGenerationError("The model is temporarily unavailable.")

    async def _meter(
        self, name: str, status: str, *, input_tokens: int, output_tokens: int, latency_ms: int
    ) -> None:
        """Spend the tokens and write the usage row of a finished or cancelled answer.

        Shielded from cancellation, so a client that leaves at this moment does not lose the
        row, and bounded in time, so a slow database cannot hold a dead request open. Nothing
        here raises: a cancellation that is being handled must still reach the caller.
        """
        gateway, ctx = self._gateway, self._ctx
        with anyio.move_on_after(METER_TIMEOUT_SECONDS, shield=True) as scope:
            try:
                await gateway._spend(ctx, input_tokens + output_tokens)
                await gateway._usage.record(
                    ctx,
                    model=name,
                    status=status,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    latency_ms=latency_ms,
                )
            except Exception:
                log.exception("gateway.usage_failed", model=name, status=status)
        if scope.cancelled_caught:
            log.warning("gateway.usage_timeout", model=name, status=status)


# Two days: a day's count outlives the day it counts, whatever the store's clock says.
BUDGET_TTL_SECONDS = 2 * 86_400


def _budget_key(tenant_id: UUID, now: datetime) -> str:
    return f"budget:{tenant_id}:{now:%Y%m%d}"


def _cache_key(tenant_id: UUID, route: str, models: Sequence[str], request: ChatRequest) -> str:
    # The route's models are part of the key: after a model change, the old model's replies
    # are not served as the new one's.
    body = json.dumps([route, list(models), request.cache_payload()], sort_keys=True, default=str)
    return f"cache:{tenant_id}:{hashlib.sha256(body.encode()).hexdigest()}"


def _estimate_tokens(chars: int) -> int:
    """About four characters per token for English text. Used only when the provider never
    reported the real count (an answer cancelled before it finished)."""
    return (chars + 3) // 4


def _digest(value: str) -> str:
    # Keys may be visible to whoever operates Redis; do not put user ids there in clear.
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
