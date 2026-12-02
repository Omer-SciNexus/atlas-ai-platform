"""The Voyage reranker against a fake HTTP transport."""

import json
from typing import Any

import httpx
import pytest

from app.modules.retrieval.rerank import Ranked, RerankError, VoyageReranker, create_reranker
from tests.support import make_settings


def reranker(handler: Any) -> VoyageReranker:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return VoyageReranker("key-1", "rerank-2.5", client)


async def test_request_and_sorted_result() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "relevance_score": 0.2},
                    {"index": 2, "relevance_score": 0.9},
                    {"index": 1, "relevance_score": 0.5},
                ]
            },
        )

    result = await reranker(handler).rerank("q", ["a", "b", "c"], top_k=2)
    assert result == [Ranked(2, 0.9), Ranked(1, 0.5)]
    body = json.loads(seen[0].content)
    assert body == {
        "query": "q",
        "documents": ["a", "b", "c"],
        "model": "rerank-2.5",
        "top_k": 2,
        "truncation": True,
    }
    assert seen[0].headers["authorization"] == "Bearer key-1"
    assert str(seen[0].url) == VoyageReranker.URL


async def test_top_k_is_capped_at_the_number_of_passages() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"index": 0, "relevance_score": 1.0}]})

    await reranker(handler).rerank("q", ["only"], top_k=10)
    assert bodies[0]["top_k"] == 1


async def test_no_passages_makes_no_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    assert await reranker(handler).rerank("q", [], top_k=3) == []


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={}),
        httpx.Response(429, json={}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"nodata": []}),
        httpx.Response(200, json={"data": [{"index": 5, "relevance_score": 1.0}]}),
        httpx.Response(200, json={"data": [{"index": -1, "relevance_score": 1.0}]}),
        httpx.Response(200, json={"data": [{"index": "x", "relevance_score": 1.0}]}),
    ],
)
async def test_bad_responses_raise_rerank_error(response: httpx.Response) -> None:
    with pytest.raises(RerankError):
        await reranker(lambda request: response).rerank("q", ["a", "b"], top_k=2)


@pytest.mark.parametrize(
    "error", [httpx.ConnectError("down"), httpx.ReadTimeout("slow")], ids=["down", "timeout"]
)
async def test_transport_error_raises_rerank_error(error: Exception) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(RerankError):
        await reranker(handler).rerank("q", ["a"], top_k=1)


async def test_a_slow_reranker_gives_up_after_a_few_seconds() -> None:
    timeouts: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, json={"data": []})

    await reranker(handler).rerank("q", ["a"], top_k=1)
    # Retrieval then keeps the fused order; a long wait would slow every question.
    assert VoyageReranker.TIMEOUT_SECONDS == 3.0
    assert timeouts[0]["read"] == 3.0


def test_create_reranker() -> None:
    client = httpx.AsyncClient()
    assert create_reranker(make_settings(), client) is None
    built = create_reranker(
        make_settings(rerank_provider="voyage", voyage_api_key="k", rerank_model="rerank-2.5-lite"),
        client,
    )
    assert isinstance(built, VoyageReranker)
    assert built.model == "rerank-2.5-lite"
