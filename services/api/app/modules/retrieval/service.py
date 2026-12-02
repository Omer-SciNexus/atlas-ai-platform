"""The retrieval pipeline: search, fuse, rerank.

::

    question ──► vector search  (meaning)  ─┐
             └─► keyword search (exact words) ─┴─► reciprocal rank fusion ─► rerank ─► top k

Each step can be switched off in settings, which is how the evaluation suite compares them
(see ``evals/``). The reasons are in docs/adr/0010.
"""

import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.llm.embeddings import Embedder
from app.modules.retrieval.rerank import Reranker, RerankError
from app.modules.retrieval.store import SearchHit, VectorStore

log = structlog.get_logger(__name__)

# The constant from the original RRF paper (Cormack et al., 2009). It damps the advantage of
# the very first ranks, so a passage ranked well by both searches beats one ranked first by
# only one of them.
RRF_K = 60

Mode = Literal["vector", "keyword", "hybrid"]

# Opens a database session (a transaction) and closes it when the block ends.
SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[SearchHit]], *, k: int = RRF_K
) -> list[SearchHit]:
    """Merge rankings by summing ``1 / (k + rank)`` over the lists a passage appears in.

    Only ranks are used, never the scores: a cosine similarity and a text rank are on
    different scales and cannot be added.
    """
    scores: dict[UUID, float] = {}
    first_seen: dict[UUID, SearchHit] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (k + rank)
            first_seen.setdefault(hit.chunk_id, hit)
    ordered = sorted(scores, key=lambda chunk_id: scores[chunk_id], reverse=True)
    return [replace(first_seen[c], score=round(scores[c], 6)) for c in ordered]


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
    mode: Mode = "hybrid"
    top_k: int = 8
    candidates: int = 30
    min_score: float = 0.0
    rerank: bool = True


@dataclass(slots=True)
class Retrieval:
    hits: list[SearchHit]
    # Milliseconds per step, for logs and the evaluation report.
    timings: dict[str, float] = field(default_factory=dict)
    reranked: bool = False


class Retriever:
    def __init__(
        self, embedder: Embedder, store: VectorStore, reranker: Reranker | None = None
    ) -> None:
        self.embedder = embedder
        self.store = store
        self.reranker = reranker

    async def retrieve(
        self, session: AsyncSession, query: str, config: RetrievalConfig
    ) -> Retrieval:
        """Retrieve inside the caller's session (and transaction)."""

        @asynccontextmanager
        async def same_session() -> AsyncIterator[AsyncSession]:
            yield session

        return await self.retrieve_in(same_session, query, config)

    async def retrieve_in(
        self, open_session: SessionScope, query: str, config: RetrievalConfig
    ) -> Retrieval:
        """Retrieve, holding a database connection only while the searches run.

        The query embedding is computed before the session is opened and the reranker runs
        after it is closed: both wait on the network, and a pooled connection held through
        that wait is one another request cannot use.
        """
        timings: dict[str, float] = {}
        # Without a reranker the fused list is the answer, so only top_k are needed.
        use_reranker = config.rerank and self.reranker is not None
        pool = max(config.candidates, config.top_k) if use_reranker else config.top_k
        branch_size = max(config.candidates, config.top_k)

        embedding: list[float] | None = None
        if config.mode in ("vector", "hybrid"):
            started = time.perf_counter()
            embedding = await self.embedder.embed_query(query)
            timings["embed_ms"] = _since(started)

        rankings: list[list[SearchHit]] = []
        async with open_session() as session:
            if embedding is not None:
                started = time.perf_counter()
                rankings.append(
                    await self.store.search(
                        session,
                        embedding,
                        top_k=branch_size if config.mode == "hybrid" else pool,
                        min_score=config.min_score,
                        embedding_model=self.embedder.model,
                    )
                )
                timings["vector_ms"] = _since(started)
            if config.mode in ("keyword", "hybrid"):
                started = time.perf_counter()
                rankings.append(
                    await self.store.keyword_search(
                        session, query, top_k=branch_size if config.mode == "hybrid" else pool
                    )
                )
                timings["keyword_ms"] = _since(started)

        candidates = reciprocal_rank_fusion(rankings) if len(rankings) > 1 else rankings[0]
        candidates = candidates[:pool]

        reranked = False
        if use_reranker and self.reranker is not None and candidates:
            started = time.perf_counter()
            try:
                ranked = await self.reranker.rerank(
                    query, [_rerank_text(h) for h in candidates], top_k=config.top_k
                )
            except RerankError as exc:
                # Degrade, do not fail: the fused order is still a good order.
                log.warning("retrieval.rerank_failed", error=str(exc))
            else:
                candidates = [replace(candidates[r.index], score=round(r.score, 6)) for r in ranked]
                reranked = True
            timings["rerank_ms"] = _since(started)

        return Retrieval(hits=candidates[: config.top_k], timings=timings, reranked=reranked)


def _rerank_text(hit: SearchHit) -> str:
    # The same context the embedding saw at ingestion: a passage reads better with its title.
    return "\n".join(part for part in (hit.document_title, hit.heading, hit.content) if part)


def _since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)
