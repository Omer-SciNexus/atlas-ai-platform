"""The retrieval pipeline (search, fuse, rerank) with fake parts, and the keyword query."""

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.modules.retrieval.rerank import Ranked, RerankError
from app.modules.retrieval.service import (
    RRF_K,
    RetrievalConfig,
    Retriever,
    reciprocal_rank_fusion,
)
from app.modules.retrieval.store import MAX_KEYWORD_TERMS, SearchHit, keyword_query


def hit(name: str, score: float = 0.5) -> SearchHit:
    return SearchHit(
        chunk_id=uuid.uuid5(uuid.NAMESPACE_DNS, name),
        document_id=uuid.uuid5(uuid.NAMESPACE_URL, name),
        document_title=f"Doc {name}",
        ordinal=0,
        content=f"content {name}",
        heading=None,
        page=None,
        char_start=0,
        char_end=10,
        score=score,
    )


def names(hits: Sequence[SearchHit]) -> list[str]:
    return [h.document_title.removeprefix("Doc ") for h in hits]


# ---- Fusion ---------------------------------------------------------------------------


def test_rrf_scores_are_sums_of_reciprocal_ranks() -> None:
    a, b, c = hit("a"), hit("b"), hit("c")
    fused = reciprocal_rank_fusion([[a, b], [b, c]])
    scores = {h.document_title: h.score for h in fused}
    assert scores["Doc b"] == round(1 / (RRF_K + 2) + 1 / (RRF_K + 1), 6)
    assert scores["Doc a"] == round(1 / (RRF_K + 1), 6)
    assert scores["Doc c"] == round(1 / (RRF_K + 2), 6)
    # In both lists beats first in only one list.
    assert names(fused) == ["b", "a", "c"]


def test_rrf_ignores_original_scores() -> None:
    fused = reciprocal_rank_fusion([[hit("a", 0.01)], [hit("b", 99.0)]])
    assert fused[0].score == fused[1].score


def test_rrf_of_one_list_keeps_its_order_and_of_none_is_empty() -> None:
    assert names(reciprocal_rank_fusion([[hit("x"), hit("y"), hit("z")]])) == ["x", "y", "z"]
    assert reciprocal_rank_fusion([]) == []
    assert reciprocal_rank_fusion([[], []]) == []


# ---- Retriever ------------------------------------------------------------------------


class FakeEmbedder:
    model = "fake"

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0] for _ in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return [1.0]


@dataclass
class FakeStore:
    vector: list[SearchHit] = field(default_factory=list)
    keyword: list[SearchHit] = field(default_factory=list)
    calls: list[tuple[str, int]] = field(default_factory=list)
    models: list[str | None] = field(default_factory=list)
    # Shared with the test, to see when a session is open.
    log: list[str] = field(default_factory=list)

    async def replace_document(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError

    async def search(
        self,
        session: Any,
        embedding: Sequence[float],
        *,
        top_k: int,
        min_score: float,
        embedding_model: str | None = None,
    ) -> list[SearchHit]:
        self.calls.append(("vector", top_k))
        self.models.append(embedding_model)
        self.log.append(f"vector search in {session}")
        return self.vector[:top_k]

    async def keyword_search(self, session: Any, query: str, *, top_k: int) -> list[SearchHit]:
        self.calls.append(("keyword", top_k))
        self.log.append(f"keyword search in {session}")
        return self.keyword[:top_k]


class FakeReranker:
    model = "fake-rerank"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.seen: list[str] = []

    async def rerank(self, query: str, passages: Sequence[str], *, top_k: int) -> list[Ranked]:
        self.seen = list(passages)
        if self.fail:
            raise RerankError("down")
        # Reverse order, with descending scores.
        n = len(passages)
        return [Ranked(i, float(i + 1) / n) for i in reversed(range(n))][:top_k]


def store() -> FakeStore:
    return FakeStore(
        vector=[hit("v1"), hit("both"), hit("v2")],
        keyword=[hit("both"), hit("k1"), hit("k2")],
    )


async def test_vector_mode_uses_only_vector_search() -> None:
    s, embedder = store(), FakeEmbedder()
    result = await Retriever(embedder, s).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="vector", top_k=2),
    )
    assert names(result.hits) == ["v1", "both"]
    assert [c[0] for c in s.calls] == ["vector"]
    assert embedder.queries == ["q"]
    assert "embed_ms" in result.timings
    assert "keyword_ms" not in result.timings


async def test_keyword_mode_does_not_embed() -> None:
    s, embedder = store(), FakeEmbedder()
    result = await Retriever(embedder, s).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="keyword", top_k=3),
    )
    assert names(result.hits) == ["both", "k1", "k2"]
    assert embedder.queries == []
    assert [c[0] for c in s.calls] == ["keyword"]


async def test_hybrid_mode_fuses_both_searches() -> None:
    s = store()
    result = await Retriever(FakeEmbedder(), s).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="hybrid", top_k=3, candidates=10),
    )
    assert names(result.hits)[0] == "both"
    assert len(result.hits) == 3
    assert s.calls == [("vector", 10), ("keyword", 10)]
    assert not result.reranked


async def test_reranker_reorders_candidates_and_replaces_scores() -> None:
    reranker = FakeReranker()
    result = await Retriever(FakeEmbedder(), store(), reranker).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="hybrid", top_k=2, candidates=10),
    )
    assert result.reranked
    assert len(reranker.seen) == 5  # all fused candidates
    assert reranker.seen[0].startswith("Doc both")  # title goes with the passage
    assert len(result.hits) == 2
    assert result.hits[0].score >= result.hits[1].score
    assert "rerank_ms" in result.timings


async def test_reranker_failure_keeps_the_fused_order() -> None:
    fused = await Retriever(FakeEmbedder(), store()).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="hybrid", top_k=3),
    )
    result = await Retriever(FakeEmbedder(), store(), FakeReranker(fail=True)).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="hybrid", top_k=3),
    )
    assert not result.reranked
    assert names(result.hits) == names(fused.hits)


async def test_rerank_can_be_switched_off_per_request() -> None:
    reranker = FakeReranker()
    result = await Retriever(FakeEmbedder(), store(), reranker).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="hybrid", top_k=3, rerank=False),
    )
    assert not result.reranked
    assert reranker.seen == []


async def test_vector_search_is_limited_to_the_query_embedding_model() -> None:
    s = store()
    await Retriever(FakeEmbedder(), s).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="hybrid", top_k=3),
    )
    # Chunks embedded by another model are in another vector space.
    assert s.models == ["fake"]


async def test_a_session_is_open_only_while_the_searches_run() -> None:
    s = store()
    log = s.log

    class LoggingEmbedder(FakeEmbedder):
        async def embed_query(self, text: str) -> list[float]:
            log.append("embed")
            return await super().embed_query(text)

    class LoggingReranker(FakeReranker):
        async def rerank(self, query: str, passages: Sequence[str], *, top_k: int) -> list[Ranked]:
            log.append("rerank")
            return await super().rerank(query, passages, top_k=top_k)

    @asynccontextmanager
    async def open_session() -> AsyncIterator[Any]:
        log.append("open")
        yield "session-1"
        log.append("close")

    result = await Retriever(LoggingEmbedder(), s, LoggingReranker()).retrieve_in(
        open_session, "q", RetrievalConfig(mode="hybrid", top_k=3)
    )
    assert result.reranked
    # The embedding and the rerank wait on the network with no connection held.
    assert log == [
        "embed",
        "open",
        "vector search in session-1",
        "keyword search in session-1",
        "close",
        "rerank",
    ]


async def test_no_candidates_skips_the_reranker() -> None:
    reranker = FakeReranker()
    result = await Retriever(FakeEmbedder(), FakeStore(), reranker).retrieve(
        None,  # type: ignore[arg-type]
        "q",
        RetrievalConfig(mode="hybrid", top_k=3),
    )
    assert result.hits == []
    assert reranker.seen == []


# ---- Keyword query --------------------------------------------------------------------


def test_keyword_query_ors_the_words() -> None:
    assert keyword_query("How did net interest income change?") == (
        "how or did or net or interest or income or change"
    )


def test_keyword_query_keeps_hyphenated_and_dotted_tokens() -> None:
    assert (
        keyword_query("Form 10-K for the U.S. bank") == "form or 10-k or for or the or u.s or bank"
    )


@pytest.mark.parametrize("text", ["", "   ", "?!", "--- ...", "___"])
def test_keyword_query_without_words_is_none(text: str) -> None:
    assert keyword_query(text) is None


def test_keyword_query_is_capped() -> None:
    query = keyword_query(" ".join(f"w{i}" for i in range(100)))
    assert query is not None
    assert len(query.split(" or ")) == MAX_KEYWORD_TERMS


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # The user's own "or" would be read as an operator next to the joining ones.
        ("cash or stock", "cash or stock"),
        ("Cash OR stock dividends", "cash or stock or dividends"),
        ("or", None),
        # "and" is a stop word, not an operator; Postgres drops it.
        ("cash and stock", "cash or and or stock"),
    ],
)
def test_keyword_query_drops_the_users_or(text: str, expected: str | None) -> None:
    assert keyword_query(text) == expected


def test_keyword_query_drops_query_syntax_characters() -> None:
    query = keyword_query('"exact phrase" -excluded (group) & | ! :*')
    assert query == "exact or phrase or excluded or group"
