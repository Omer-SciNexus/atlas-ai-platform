"""The LLM gateway with fake models, an in-memory counter store and a fake usage recorder."""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Coroutine, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import anyio
import pytest

from app.modules.gateway import gateway as gateway_module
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
    _budget_key,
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
    finish_reason: str | None = "stop"

    async def complete(self, request: ChatRequest) -> ChatResult:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return ChatResult(
            content=f"from {self.name}",
            model=self.name,
            input_tokens=self.tokens[0],
            output_tokens=self.tokens[1],
            finish_reason=self.finish_reason,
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


async def test_a_reply_cut_off_at_the_token_limit_is_not_cached() -> None:
    model = FakeModel("m1", finish_reason="length")
    gw = gateway(model)
    await gw.complete(ctx(), REQUEST)
    await gw.complete(ctx(), REQUEST)
    assert model.calls == 2


async def test_a_fallback_models_reply_is_not_cached() -> None:
    main = FakeModel("m1", errors=[retryable(), retryable()])
    backup = FakeModel("m2")
    gw = gateway(main, backup)
    assert (await gw.complete(ctx(), REQUEST)).content == "from m2"
    assert (await gw.complete(ctx(), REQUEST)).content == "from m2"
    assert backup.calls == 2
    # Once the main model answers, its reply is cached.
    assert (await gw.complete(ctx(), REQUEST)).content == "from m1"
    assert (await gw.complete(ctx(), REQUEST)).content == "from m1"
    assert main.calls == 3


async def test_the_cache_key_includes_the_routes_models() -> None:
    store = MemoryCounterStore()
    old, new = FakeModel("old-model"), FakeModel("new-model")
    await gateway(old, store=store).complete(ctx(), REQUEST)
    # Same store and request, after a model change: the old model's reply is not served.
    assert (await gateway(new, store=store).complete(ctx(), REQUEST)).content == "from new-model"
    assert new.calls == 1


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


async def test_spending_on_an_empty_store_starts_from_the_database() -> None:
    # As after a restart or a Redis flush: no count for today in the store, and the call did
    # not go through admit first (an agent step, the evaluation suite).
    usage = FakeUsage(tokens_today=100)
    store = MemoryCounterStore()
    gw = gateway(
        FakeModel("m1", tokens=(60, 40)), usage=usage, store=store, gateway_daily_token_budget=500
    )
    await gw.complete(ctx(), REQUEST, cache=False)
    assert await store.get(_budget_key(TENANT_A, NOON)) == 200
    await gw.complete(ctx(), REQUEST, cache=False)
    assert await store.get(_budget_key(TENANT_A, NOON)) == 300
    assert usage.today_calls == 1


async def test_no_budget_means_no_spending_and_no_database_read() -> None:
    usage = FakeUsage(tokens_today=100)
    store = MemoryCounterStore()
    gw = gateway(FakeModel("m1"), usage=usage, store=store, gateway_daily_token_budget=0)
    await gw.complete(ctx(), REQUEST, cache=False)
    assert await store.get(_budget_key(TENANT_A, NOON)) is None
    assert usage.today_calls == 0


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


async def test_searches_have_their_own_rate_limit_and_no_budget() -> None:
    usage = FakeUsage(tokens_today=10**9)
    gw = gateway(
        usage=usage,
        gateway_user_requests_per_minute=1,
        gateway_search_requests_per_minute=2,
        gateway_daily_token_budget=100,
    )
    await gw.admit_search(ctx(subject="alice"))
    await gw.admit_search(ctx(subject="alice"))
    with pytest.raises(RateLimitedError) as info:
        await gw.admit_search(ctx(subject="alice"))
    assert info.value.retry_after == 30
    await gw.admit_search(ctx(subject="bob"))
    assert usage.today_calls == 0  # a search is not refused for the token budget
    # Searching did not use up alice's questions (the budget refuses this one, not the rate).
    with pytest.raises(BudgetExceededError):
        await gw.admit(ctx(subject="alice"))


async def test_search_rate_limit_fails_open_when_the_store_is_down() -> None:
    gw = gateway(store=DownStore(), gateway_search_requests_per_minute=1)
    for _ in range(3):
        await gw.admit_search(ctx())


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
    error: AnswerGenerationError = field(default_factory=lambda: AnswerGenerationError("busy"))

    async def stream_answer(
        self, question: str, passages: Sequence[Passage]
    ) -> AsyncIterator[AnswerEvent]:
        self.calls += 1
        for i, event in enumerate(self.events):
            if self.fail_after is not None and i == self.fail_after:
                raise self.error
            yield event
        if self.fail_after is not None and self.fail_after >= len(self.events):
            raise self.error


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


async def test_a_refused_answer_request_does_not_fall_back_or_trip_the_breaker() -> None:
    usage = FakeUsage()
    breaker = CircuitBreaker(1, 60.0, clock=lambda: 0.0)
    refused = FakeAnswers(
        [], fail_after=0, error=AnswerGenerationError("rejected", retryable=False)
    )
    good = FakeAnswers([FINISHED])
    gw = gateway(usage=usage, breaker=breaker, answers=[("a1", refused), ("a2", good)])
    answers = gw.answers(ctx())
    assert answers is not None
    with pytest.raises(AnswerGenerationError, match="rejected"):
        await collect(answers.stream_answer("q", []))
    assert good.calls == 0  # every model would refuse the same request
    assert breaker.available("a1")  # the model is fine; the request was not
    assert [(r["model"], r["status"]) for r in usage.rows] == [("a1", "error")]


async def test_a_retryable_answer_failure_trips_the_breaker() -> None:
    breaker = CircuitBreaker(1, 60.0, clock=lambda: 0.0)
    gw = gateway(
        breaker=breaker,
        answers=[("a1", FakeAnswers([], fail_after=0)), ("a2", FakeAnswers([FINISHED]))],
    )
    answers = gw.answers(ctx())
    assert answers is not None
    assert await collect(answers.stream_answer("q", [])) == [FINISHED]
    assert not breaker.available("a1")


async def test_no_answer_chain_means_no_generator() -> None:
    assert gateway().answers(ctx()) is None


async def test_close_closes_the_generators_that_own_a_client() -> None:
    class Owning(FakeAnswers):
        closed = False

        async def aclose(self) -> None:
            self.closed = True

    owning = Owning([FINISHED])
    gw = gateway(answers=[("a1", FakeAnswers([FINISHED])), ("a2", owning)])
    await gw.aclose()
    assert owning.closed


# ---- Answers the client stopped reading -------------------------------------------------


class Hanging:
    """Writes 40 characters, then never finishes, like a long answer still being written."""

    def __init__(self) -> None:
        self.waiting = asyncio.Event()

    async def stream_answer(
        self, question: str, passages: Sequence[Passage]
    ) -> AsyncIterator[AnswerEvent]:
        yield TextDelta(0, "x" * 40)
        self.waiting.set()
        await asyncio.Event().wait()
        yield FINISHED  # never reached


class SlowUsage(FakeUsage):
    """A usage write that takes a while, so a cancellation can hit it."""

    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay

    async def record(self, ctx: CallContext, **fields: Any) -> None:
        await asyncio.sleep(self.delay)
        await super().record(ctx, **fields)


# 40 characters in: 8 of question, 1 of title and 31 of passage text. 40 characters out.
QUESTION = "q" * 8
PASSAGES = [Passage("t", "p" * 31)]
ESTIMATE = {"input_tokens": 10, "output_tokens": 10}


def cancelled_rows(usage: FakeUsage) -> list[dict[str, Any]]:
    return [r for r in usage.rows if r["status"] == "cancelled"]


async def test_an_answer_cancelled_by_the_server_is_metered_with_estimated_tokens() -> None:
    # Starlette cancels the response's task group when the client disconnects. Its cancel
    # scope would also cancel every later await, so the write must be shielded.
    usage = SlowUsage(delay=0.01)
    store = MemoryCounterStore()
    hanging = Hanging()
    gw = gateway(usage=usage, store=store, answers=[("a1", hanging)])
    answers = gw.answers(ctx())
    assert answers is not None
    seen: list[AnswerEvent] = []

    async def consume() -> None:
        async for event in answers.stream_answer(QUESTION, PASSAGES):
            seen.append(event)

    async with anyio.create_task_group() as group:
        group.start_soon(consume)
        await hanging.waiting.wait()
        group.cancel_scope.cancel()

    assert seen == [TextDelta(0, "x" * 40)]
    rows = cancelled_rows(usage)
    assert len(rows) == 1
    assert {k: rows[0][k] for k in ESTIMATE} == ESTIMATE
    assert rows[0]["model"] == "a1"
    # The estimate counts against the budget too.
    assert await store.get(_budget_key(TENANT_A, NOON)) == 20


async def test_a_cancelled_task_is_metered_and_still_cancelled() -> None:
    usage = FakeUsage()
    hanging = Hanging()
    answers = gateway(usage=usage, answers=[("a1", hanging)]).answers(ctx())
    assert answers is not None

    async def consume() -> None:
        async for _ in answers.stream_answer(QUESTION, PASSAGES):
            pass

    task = asyncio.create_task(consume())
    await hanging.waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(cancelled_rows(usage)) == 1


async def test_a_stream_closed_early_is_metered() -> None:
    # The other way a response ends early: its iterator is closed (GeneratorExit).
    usage = FakeUsage()
    answers = gateway(usage=usage, answers=[("a1", Hanging())]).answers(ctx())
    assert answers is not None
    stream = answers.stream_answer(QUESTION, PASSAGES)
    assert await anext(stream) == TextDelta(0, "x" * 40)
    await stream.aclose()  # type: ignore[attr-defined]
    rows = cancelled_rows(usage)
    assert len(rows) == 1
    assert {k: rows[0][k] for k in ESTIMATE} == ESTIMATE


async def test_a_finished_answer_closed_late_is_metered_once() -> None:
    usage = FakeUsage()
    answers = gateway(usage=usage, answers=[("a1", FakeAnswers([FINISHED]))]).answers(ctx())
    assert answers is not None
    stream = answers.stream_answer("q", [])
    assert await anext(stream) == FINISHED
    await stream.aclose()  # type: ignore[attr-defined]
    assert [r["status"] for r in usage.rows] == ["ok"]


async def test_metering_a_cancelled_answer_cannot_hang(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway_module, "METER_TIMEOUT_SECONDS", 0.05)
    hanging = Hanging()
    answers = gateway(usage=SlowUsage(delay=3600), answers=[("a1", hanging)]).answers(ctx())
    assert answers is not None

    async def consume() -> None:
        async for _ in answers.stream_answer(QUESTION, PASSAGES):
            pass

    task = asyncio.create_task(consume())
    await hanging.waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)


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
