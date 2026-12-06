import json
import math
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest

from app.modules.documents.models import EMBEDDING_DIMENSIONS
from app.modules.llm.embeddings import (
    EmbeddingError,
    HashEmbedder,
    VoyageEmbedder,
    create_embedder,
    estimate_tokens,
    parse_retry_after,
    token_batches,
)
from tests.support import make_settings


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


async def test_hash_embedder_returns_unit_vectors_of_the_right_size() -> None:
    vectors = await HashEmbedder().embed_documents(["Net interest income rose.", "", "!!!"])
    for vector in vectors:
        assert len(vector) == EMBEDDING_DIMENSIONS
        assert math.isclose(math.sqrt(sum(v * v for v in vector)), 1.0, rel_tol=1e-9)


async def test_hash_embedder_ranks_texts_that_share_words_higher() -> None:
    embedder = HashEmbedder()
    query = await embedder.embed_query("What was net interest income?")
    related, unrelated = await embedder.embed_documents(
        ["Net interest income was 12 billion.", "The office moved to a new building."]
    )
    assert _cosine(query, related) > _cosine(query, unrelated) + 0.2


async def test_hash_embedder_is_deterministic() -> None:
    assert await HashEmbedder().embed_query("same text") == await HashEmbedder().embed_query(
        "same text"
    )


def _voyage(handler: Any, **options: Any) -> tuple[VoyageEmbedder, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return VoyageEmbedder("secret-key", "voyage-3.5", client, **options), client


def _record_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr("app.modules.llm.embeddings.asyncio.sleep", fake_sleep)
    return delays


def _ok(request: httpx.Request) -> httpx.Response:
    texts = json.loads(request.content)["input"]
    # Returned out of order on purpose: the client must sort by "index".
    data = [
        {"index": i, "embedding": [float(i)] * EMBEDDING_DIMENSIONS}
        for i in reversed(range(len(texts)))
    ]
    return httpx.Response(200, json={"data": data})


async def test_voyage_batches_documents_and_keeps_their_order() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer secret-key"
        requests.append(json.loads(request.content))
        return _ok(request)

    embedder, client = _voyage(handler)
    async with client:
        vectors = await embedder.embed_documents([f"text {i}" for i in range(150)])

    assert [len(r["input"]) for r in requests] == [64, 64, 22]
    assert all(r["input_type"] == "document" for r in requests)
    assert all(r["output_dimension"] == EMBEDDING_DIMENSIONS for r in requests)
    assert len(vectors) == 150
    assert [v[0] for v in vectors[:3]] == [0.0, 1.0, 2.0]


async def test_voyage_embeds_queries_as_queries() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["input_type"])
        return _ok(request)

    embedder, client = _voyage(handler)
    async with client:
        await embedder.embed_query("what is tier 1 capital?")
    assert seen == ["query"]


async def test_voyage_retries_rate_limits_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr("app.modules.llm.embeddings.asyncio.sleep", fake_sleep)
    statuses = iter([429, 503, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        return _ok(request) if status == 200 else httpx.Response(status)

    embedder, client = _voyage(handler)
    async with client:
        assert len(await embedder.embed_query("q")) == EMBEDDING_DIMENSIONS
    assert delays == [2.0, 4.0]


async def test_voyage_gives_up_after_repeated_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_sleep(seconds: float) -> None:
        pass

    monkeypatch.setattr("app.modules.llm.embeddings.asyncio.sleep", fake_sleep)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("no route")

    embedder, client = _voyage(handler)
    async with client:
        with pytest.raises(EmbeddingError, match="unavailable"):
            await embedder.embed_query("q")
    assert calls == VoyageEmbedder.QUERY_RETRY.attempts


async def test_voyage_does_not_retry_a_rejected_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"detail": "bad key"})

    embedder, client = _voyage(handler)
    async with client:
        with pytest.raises(EmbeddingError, match="rejected: 401"):
            await embedder.embed_query("q")
    assert calls == 1


async def test_voyage_rejects_vectors_of_the_wrong_size() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

    embedder, client = _voyage(handler)
    async with client:
        with pytest.raises(EmbeddingError, match="wrong shape"):
            await embedder.embed_query("q")


async def test_factory_follows_the_settings() -> None:
    async with httpx.AsyncClient() as client:
        assert isinstance(create_embedder(make_settings(), client), HashEmbedder)
        voyage = create_embedder(
            make_settings(embedding_provider="voyage", voyage_api_key="k"), client
        )
        assert isinstance(voyage, VoyageEmbedder)
        assert voyage.model == "voyage-4"


def test_token_batches_respect_both_limits() -> None:
    texts = ["x" * 2_999] * 10  # 1,000 estimated tokens each
    assert [len(b) for b in token_batches(texts, max_tokens=3_500, max_texts=64)] == [3, 3, 3, 1]
    assert [len(b) for b in token_batches(["a"] * 10, max_tokens=8_000, max_texts=4)] == [4, 4, 2]
    # A text over the budget on its own still gets sent, alone.
    assert [len(b) for b in token_batches(["x" * 9_000, "a"], max_tokens=100, max_texts=64)] == [
        1,
        1,
    ]
    assert token_batches([], max_tokens=100, max_texts=64) == []


def test_token_estimate_errs_on_the_high_side() -> None:
    # English runs at about 4 characters per token; the estimate must not be lower.
    text = "Net interest income rose 12 percent over the prior year. " * 20
    assert estimate_tokens(text) >= len(text) / 4


async def test_voyage_cuts_document_batches_by_tokens() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sizes.append(len(json.loads(request.content)["input"]))
        return _ok(request)

    embedder, client = _voyage(handler, batch_tokens=1_000)
    async with client:
        vectors = await embedder.embed_documents([f"{i} " + "y" * 900 for i in range(10)])
    assert sizes == [3, 3, 3, 1]
    assert len(vectors) == 10


@pytest.mark.parametrize(
    ("value", "expected"),
    [("7", 7.0), ("1.5", 1.5), ("soon", None), ("nan", None), ("inf", None)],
)
def test_retry_after_in_seconds(value: str, expected: float | None) -> None:
    assert parse_retry_after(value) == expected


def test_retry_after_as_an_http_date() -> None:
    seconds = parse_retry_after(format_datetime(datetime.now(UTC) + timedelta(seconds=30), True))
    assert seconds is not None
    assert 25 < seconds <= 30


async def test_voyage_documents_honour_retry_after_with_a_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays = _record_sleeps(monkeypatch)
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(429, headers={"Retry-After": "3600"}),
            httpx.Response(503, headers={"Retry-After": "-5"}),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return next(responses, None) or _ok(request)

    embedder, client = _voyage(handler)
    async with client:
        await embedder.embed_documents(["a passage"])
    assert delays == [7.0, VoyageEmbedder.DOCUMENT_RETRY.max_wait, 0.0]


async def test_voyage_documents_back_off_longer_on_rate_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays = _record_sleeps(monkeypatch)
    statuses = iter([429, 429, 429, 500])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(statuses, 200)
        return _ok(request) if status == 200 else httpx.Response(status)

    embedder, client = _voyage(handler)
    async with client:
        await embedder.embed_documents(["a passage"])
    # A per-minute limit is not over in two seconds; a server error may be.
    assert delays == [20.0, 40.0, 60.0, 16.0]


async def test_voyage_queries_do_not_wait_long(monkeypatch: pytest.MonkeyPatch) -> None:
    delays = _record_sleeps(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "60"})

    embedder, client = _voyage(handler)
    async with client:
        with pytest.raises(EmbeddingError, match="unavailable"):
            await embedder.embed_query("q")
    assert delays == [10.0, 10.0, 10.0]


async def test_finished_batches_are_not_embedded_again_after_a_later_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _record_sleeps(monkeypatch)
    sent: list[list[str]] = []
    failing = True

    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        sent.append(texts)
        if failing and "second" in texts[0]:
            return httpx.Response(503)
        return _ok(request)

    texts = ["first " + "y" * 1_500, "second " + "y" * 1_500]
    embedder, client = _voyage(handler, batch_tokens=600)  # one text per batch
    async with client:
        with pytest.raises(EmbeddingError):
            await embedder.embed_documents(texts)
        failing = False
        sent.clear()
        vectors = await embedder.embed_documents(texts)

    assert sent == [[texts[1]]]  # the first batch came from memory
    assert len(vectors) == 2
