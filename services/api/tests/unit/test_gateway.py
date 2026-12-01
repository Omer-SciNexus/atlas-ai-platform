"""The LLM gateway with fake models, an in-memory counter store and a fake usage recorder."""

import time
import uuid
from collections.abc import AsyncIterator, Coroutine, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from app.modules.gateway.chat import ChatRequest, ChatResult, Message, ModelError
from app.modules.gateway.counters import CounterStoreUnavailableError, MemoryCounterStore
from app.modules.gateway.gateway import (
    BudgetExceededError,
    CallContext,
    CircuitBreaker,
    Gateway,
    NamedAnswerGenerator,
    RateLimitedError,
    UsageRecorder,
)
from app.modules.llm.answers import (
    AnswerEvent,
    AnswerGenerationError,
    Finished,
    Passage,
    TextDelta,
)
from tests.support import make_settings

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()
NOON = datetime(2026, 12, 1, 12, 0, 30, tzinfo=UTC)


class FakeUsage(UsageRecorder):
    def __init__(self, tokens_today: int = 0) -> None:
        self.rows: list[dict[str, Any]] = []
        self.today = tokens_today
        self.today_calls = 0

    async def record(self, ctx: CallContext, **fields: Any) -> None:
        self.rows.append({"tenant": ctx.tenant_id, "purpose": ctx.purpose, **fields})

    async def tokens_today(self, tenant_id: uuid.UUID) -> int:
        self.today_calls += 1
        return self.today


@dataclass
class FakeModel:
    name: str
    errors: list[ModelError] = field(default_factory=list)
    calls: int = 0
    tokens: tuple[int, int] = (10, 5)

    async def complete(self, request: ChatRequest) -> ChatResult:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return ChatResult(
            content=f"from {self.name}",
            model=self.name,
            input_tokens=self.tokens[0],
            output_tokens=self.tokens[1],
        )


class DownStore(MemoryCounterStore):
    async def incr(self, key: str, amount: int, ttl_seconds: int) -> int:
        raise CounterStoreUnavailableError("down")

    async def get(self, key: str) -> int | None:
        raise CounterStoreUnavailableError("down")

    async def set_if_missing(self, key: str, value: int, ttl_seconds: int) -> None:
        raise CounterStoreUnavailableError("down")

    async def get_text(self, key: str) -> str | None:
        raise CounterStoreUnavailableError("down")

    async def set_text(self, key: str, value: str, ttl_seconds: int) -> None:
        raise CounterStoreUnavailableError("down")


def ctx(tenant: uuid.UUID = TENANT_A, subject: str = "alice") -> CallContext:
    return CallContext(tenant, subject, "test")


def gateway(
    *models: FakeModel,
    usage: FakeUsage | None = None,
    store: MemoryCounterStore | None = None,
    answers: Sequence[NamedAnswerGenerator] = (),
    breaker: CircuitBreaker | None = None,
    now: datetime = NOON,
    **settings: Any,
) -> Gateway:
    return Gateway(
        settings=make_settings(**settings),
        counters=store or MemoryCounterStore(),
        usage=usage or FakeUsage(),
        routes={"default": list(models)},
        answer_chain=answers,
        breaker=breaker,
        clock=lambda: now,
    )


REQUEST = ChatRequest(messages=[Message("user", "hi")])


def retryable() -> ModelError:
    return ModelError("busy", retryable=True)


# ---- Completion -----------------------------------------------------------------------


async def test_falls_back_on_retryable_errors_and_meters_each_try() -> None:
    usage = FakeUsage()
    first, second = FakeModel("m1", errors=[retryable()]), FakeModel("m2")
    result = await gateway(first, second, usage=usage).complete(ctx(), REQUEST)
    assert result.content == "from m2"
    assert [(r["model"], r["status"]) for r in usage.rows] == [("m1", "error"), ("m2", "ok")]
    assert usage.rows[1]["input_tokens"] == 10


async def test_non_retryable_error_does_not_fall_back() -> None:
    first, second = FakeModel("m1", errors=[ModelError("bad", retryable=False)]), FakeModel("m2")
    with pytest.raises(ModelError, match="bad"):
        await gateway(first, second).complete(ctx(), REQUEST)
    assert second.calls == 0


async def test_all_models_failing_raises_the_last_error() -> None:
    models = [
        FakeModel("m1", errors=[retryable()]),
        FakeModel("m2", errors=[ModelError("x", retryable=True)]),
    ]
    with pytest.raises(ModelError, match="x"):
        await gateway(*models).complete(ctx(), REQUEST)


async def test_no_models_configured() -> None:
    gw = Gateway(
        settings=make_settings(),
        counters=MemoryCounterStore(),
        usage=FakeUsage(),
        routes={},
        answer_chain=[],
    )
    assert not gw.chat_enabled
    assert not gw.answers_enabled
    with pytest.raises(ModelError) as info:
        await gw.complete(ctx(), REQUEST)
    assert not info.value.retryable


async def test_unknown_route_uses_default() -> None:
    model = FakeModel("m1")
    assert (await gateway(model).complete(ctx(), REQUEST, route="fast")).content == "from m1"


async def test_breaker_opens_after_failures_and_closes_after_cooldown() -> None:
    clock = [0.0]
    breaker = CircuitBreaker(2, 30.0, clock=lambda: clock[0])
    flaky = FakeModel("m1", errors=[retryable(), retryable()])
    backup = FakeModel("m2")
    gw = gateway(flaky, backup, breaker=breaker)

    await gw.complete(ctx(), REQUEST, cache=False)
    await gw.complete(ctx(), REQUEST, cache=False)
    assert flaky.calls == 2
    assert not breaker.available("m1")
    await gw.complete(ctx(), REQUEST, cache=False)
    assert flaky.calls == 2  # skipped while open

    clock[0] = 31.0
    assert breaker.available("m1")
    await gw.complete(ctx(), REQUEST, cache=False)
    assert flaky.calls == 3  # tried again, and now succeeds


async def test_every_model_cooling_down() -> None:
    breaker = CircuitBreaker(1, 60.0, clock=lambda: 0.0)
    breaker.failure("m1")
    with pytest.raises(ModelError, match="cooling down"):
        await gateway(FakeModel("m1"), breaker=breaker).complete(ctx(), REQUEST)


def test_breaker_success_resets_the_count() -> None:
    breaker = CircuitBreaker(2, 60.0, clock=lambda: 0.0)
    breaker.failure("m")
    breaker.success("m")
    breaker.failure("m")
    assert breaker.available("m")


async def test_deterministic_requests_are_cached_per_tenant() -> None:
    usage = FakeUsage()
    model = FakeModel("m1")
    gw = gateway(model, usage=usage)
    first = await gw.complete(ctx(TENANT_A), REQUEST)
    again = await gw.complete(ctx(TENANT_A), REQUEST)
    assert model.calls == 1
    assert again.content == first.content
    assert (again.input_tokens, again.output_tokens) == (0, 0)
    assert usage.rows[-1]["status"] == "cached"

    await gw.complete(ctx(TENANT_B), REQUEST)
    assert model.calls == 2  # another tenant never gets the first tenant's reply


async def test_cache_skipped_for_sampling_and_when_disabled() -> None:
    model = FakeModel("m1")
    gw = gateway(model)
    warm = ChatRequest(messages=REQUEST.messages, temperature=0.7)
    await gw.complete(ctx(), warm)
    await gw.complete(ctx(), warm)
    await gw.complete(ctx(), REQUEST, cache=False)
    await gw.complete(ctx(), REQUEST, cache=False)
    assert model.calls == 4


async def test_cache_store_down_still_answers() -> None:
    model = FakeModel("m1")
    result = await gateway(model, store=DownStore()).complete(ctx(), REQUEST)
    assert result.content == "from m1"


async def test_spent_tokens_count_against_the_budget() -> None:
    store = MemoryCounterStore()
    gw = gateway(FakeModel("m1", tokens=(60, 40)), store=store, gateway_daily_token_budget=150)
    await gw.admit(ctx())
    await gw.complete(ctx(), REQUEST, cache=False)
    await gw.admit(ctx())
    await gw.complete(ctx(), REQUEST, cache=False)
    with pytest.raises(BudgetExceededError):
        await gw.admit(ctx())


# ---- Admission ------------------------------------------------------------------------


async def test_rate_limit_per_user_per_minute() -> None:
    gw = gateway(FakeModel("m"), gateway_user_requests_per_minute=2)
    await gw.admit(ctx(subject="alice"))
    await gw.admit(ctx(subject="alice"))
    with pytest.raises(RateLimitedError) as info:
        await gw.admit(ctx(subject="alice"))
    assert info.value.retry_after == 30  # NOON is hh:mm:30
    await gw.admit(ctx(subject="bob"))  # someone else is not limited


async def test_rate_limit_off_and_no_subject() -> None:
    gw = gateway(FakeModel("m"), gateway_user_requests_per_minute=0)
    for _ in range(5):
        await gw.admit(ctx())
    limited = gateway(FakeModel("m"), gateway_user_requests_per_minute=1)
    for _ in range(3):
        await limited.admit(CallContext(TENANT_A, None, "system"))


async def test_budget_is_seeded_from_the_database() -> None:
    usage = FakeUsage(tokens_today=500)
    gw = gateway(FakeModel("m"), usage=usage, gateway_daily_token_budget=500)
    with pytest.raises(BudgetExceededError) as info:
        await gw.admit(ctx())
    # Retry after the next UTC midnight.
    assert info.value.retry_after == 12 * 3600 - 30
    assert usage.today_calls == 1


async def test_budget_seed_is_read_once() -> None:
    usage = FakeUsage(tokens_today=10)
    gw = gateway(FakeModel("m"), usage=usage, gateway_daily_token_budget=500)
    await gw.admit(ctx())
    await gw.admit(ctx())
    assert usage.today_calls == 1


async def test_budget_zero_means_no_limit() -> None:
    usage = FakeUsage(tokens_today=10**9)
    await gateway(FakeModel("m"), usage=usage, gateway_daily_token_budget=0).admit(ctx())
    assert usage.today_calls == 0


async def test_store_down_fails_open_for_rate_and_reads_budget_from_db() -> None:
    usage = FakeUsage(tokens_today=10)
    gw = gateway(
        FakeModel("m"),
        usage=usage,
        store=DownStore(),
        gateway_user_requests_per_minute=1,
        gateway_daily_token_budget=100,
    )
    for _ in range(3):
        await gw.admit(ctx())
    assert usage.today_calls == 3

    usage.today = 100
    with pytest.raises(BudgetExceededError):
        await gw.admit(ctx())


def test_models_listing() -> None:
    gw = gateway(FakeModel("m1"), FakeModel("m2"))
    assert gw.models == {"answer": [], "default": ["m1", "m2"]}


# ---- Streamed answers -----------------------------------------------------------------


@dataclass
class FakeAnswers:
    events: list[AnswerEvent]
    fail_after: int | None = None
    calls: int = 0

    async def stream_answer(
        self, question: str, passages: Sequence[Passage]
    ) -> AsyncIterator[AnswerEvent]:
        self.calls += 1
        for i, event in enumerate(self.events):
            if self.fail_after is not None and i == self.fail_after:
                raise AnswerGenerationError("busy")
            yield event
        if self.fail_after is not None and self.fail_after >= len(self.events):
            raise AnswerGenerationError("busy")


FINISHED = Finished("m", "stop", input_tokens=30, output_tokens=20)


async def collect(stream: AsyncIterator[AnswerEvent]) -> list[AnswerEvent]:
    return [e async for e in stream]


async def test_answers_fall_back_before_the_first_event() -> None:
    usage = FakeUsage()
    broken = FakeAnswers([TextDelta(0, "x")], fail_after=0)
    good = FakeAnswers([TextDelta(0, "hello"), FINISHED])
    gw = gateway(usage=usage, answers=[("a1", broken), ("a2", good)])
    answers = gw.answers(ctx())
    assert answers is not None
    events = await collect(answers.stream_answer("q", []))
    assert events == [TextDelta(0, "hello"), FINISHED]
    assert [(r["model"], r["status"]) for r in usage.rows] == [("a1", "error"), ("a2", "ok")]
    assert usage.rows[1]["input_tokens"] == 30


async def test_answers_do_not_fall_back_after_words_were_sent() -> None:
    broken = FakeAnswers([TextDelta(0, "partial"), FINISHED], fail_after=1)
    good = FakeAnswers([FINISHED])
    gw = gateway(answers=[("a1", broken), ("a2", good)])
    answers = gw.answers(ctx())
    assert answers is not None
    seen: list[AnswerEvent] = []

    async def consume() -> None:
        async for event in answers.stream_answer("q", []):
            seen.append(event)

    with pytest.raises(AnswerGenerationError):
        await consume()
    assert seen == [TextDelta(0, "partial")]
    assert good.calls == 0


async def test_answer_tokens_count_against_the_budget() -> None:
    store = MemoryCounterStore()
    gw = gateway(
        answers=[("a1", FakeAnswers([FINISHED]))], store=store, gateway_daily_token_budget=50
    )
    await gw.admit(ctx())
    answers = gw.answers(ctx())
    assert answers is not None
    await collect(answers.stream_answer("q", []))
    with pytest.raises(BudgetExceededError):
        await gw.admit(ctx())


async def test_no_answer_chain_means_no_generator() -> None:
    assert gateway().answers(ctx()) is None


# ---- Memory counter store -------------------------------------------------------------


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    """Drive a coroutine that never suspends, without an event loop (whose clock is patched)."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value  # type: ignore[no-any-return]
    raise AssertionError("coroutine suspended")


def test_memory_store_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    store = MemoryCounterStore()
    assert run(store.incr("k", 2, 10)) == 2
    now[0] = 105.0
    assert run(store.incr("k", 3, 10)) == 5  # the window does not slide
    now[0] = 110.0
    assert run(store.get("k")) is None
    assert run(store.incr("k", 1, 10)) == 1

    run(store.set_if_missing("s", 7, 10))
    run(store.set_if_missing("s", 9, 10))
    assert run(store.get("s")) == 7

    run(store.set_text("t", "v", 5))
    assert run(store.get_text("t")) == "v"
    now[0] = 116.0
    assert run(store.get_text("t")) is None
    assert run(store.get_text("missing")) is None
