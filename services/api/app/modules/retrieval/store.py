"""Vector storage, vector search and keyword search.

``VectorStore`` is the interface; ``PgVectorStore`` keeps vectors in Postgres with pgvector.
Keeping them in the same database as everything else means tenant isolation is the same
row-level security policy as every other table, and a document and its chunks change in one
transaction. A dedicated vector database can implement the same interface later.

Keyword search uses Postgres full-text search on a column the database computes from each
chunk. It finds what embeddings are weak at: exact names, codes and numbers ("10-K",
"Form 8-K", "CET1"). ``app.modules.retrieval.service`` fuses the two rankings.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.documents.models import Document, DocumentChunk


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    ordinal: int
    content: str
    heading: str | None
    page: int | None
    char_start: int
    char_end: int
    embedding: list[float]


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: UUID
    document_id: UUID
    document_title: str
    ordinal: int
    content: str
    heading: str | None
    page: int | None
    char_start: int
    char_end: int
    # Vector search: cosine similarity (1.0 = same direction). Keyword search: text rank.
    # After fusion or reranking: that step's score. Compare scores within one list only.
    score: float


class VectorStore(Protocol):
    async def replace_document(
        self,
        session: AsyncSession,
        *,
        tenant_id: UUID,
        document_id: UUID,
        embedding_model: str,
        records: Sequence[ChunkRecord],
    ) -> None: ...

    async def search(
        self,
        session: AsyncSession,
        embedding: Sequence[float],
        *,
        top_k: int,
        min_score: float,
        embedding_model: str | None = None,
    ) -> list[SearchHit]:
        """Nearest chunks first. With ``embedding_model``, only chunks embedded by that model:
        vectors from different models are not comparable, even at the same size."""
        ...

    async def keyword_search(
        self, session: AsyncSession, query: str, *, top_k: int
    ) -> list[SearchHit]: ...


_WORD = re.compile(r"[^\W_]+(?:[-.'][^\W_]+)*")
# Longer than any real search; also bounds the size of the query Postgres has to parse.
MAX_KEYWORD_TERMS = 32
# ``websearch_to_tsquery`` reads "or" as its OR operator, so a user's own "or" ("cash or
# stock") would become "cash or or or stock". The words are joined with "or" anyway, so the
# user's are dropped. ("-" only negates at the start of a word, which ``_WORD`` never keeps,
# and "and" is a plain stop word.)
_OPERATOR_WORDS = frozenset({"or"})


def keyword_query(text: str) -> str | None:
    """Turn a question into a ``websearch_to_tsquery`` input that matches ANY of its words.

    ``websearch_to_tsquery`` alone requires every word, and a question such as "how did net
    interest income change?" rarely has all its words in one passage. Joining the words with
    ``or`` lets the rank decide: passages with more of the words, closer together, rank
    higher. Only word characters are kept, so the input can never be a query syntax error.
    English stop words ("how", "did") are dropped by Postgres.
    """
    words = [w for w in _WORD.findall(text.lower()) if w not in _OPERATOR_WORDS]
    words = words[:MAX_KEYWORD_TERMS]
    return " or ".join(words) if words else None


class PgVectorStore:
    INSERT_BATCH = 200

    async def replace_document(
        self,
        session: AsyncSession,
        *,
        tenant_id: UUID,
        document_id: UUID,
        embedding_model: str,
        records: Sequence[ChunkRecord],
    ) -> None:
        """Swap all chunks of one document inside the caller's transaction."""
        await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
        rows = [
            {
                "tenant_id": tenant_id,
                "document_id": document_id,
                "ordinal": r.ordinal,
                "content": r.content,
                "heading": r.heading,
                "page": r.page,
                "char_start": r.char_start,
                "char_end": r.char_end,
                "embedding": r.embedding,
                "embedding_model": embedding_model,
            }
            for r in records
        ]
        for start in range(0, len(rows), self.INSERT_BATCH):
            await session.execute(insert(DocumentChunk), rows[start : start + self.INSERT_BATCH])

    async def search(
        self,
        session: AsyncSession,
        embedding: Sequence[float],
        *,
        top_k: int,
        min_score: float,
        embedding_model: str | None = None,
    ) -> list[SearchHit]:
        # The HNSW index returns the nearest vectors across all tenants, and row-level
        # security then removes the other tenants' rows. Without iterative scans, a small
        # tenant could get fewer than top_k results (or none) although it has matches.
        # With them, the index keeps scanning until enough visible rows are found.
        await session.execute(
            text("SELECT set_config('hnsw.iterative_scan', 'strict_order', true)")
        )
        distance = DocumentChunk.embedding.cosine_distance(embedding)
        stmt = (
            select(DocumentChunk, Document.title, distance.label("distance"))
            .join(Document, Document.id == DocumentChunk.document_id)
            # Old chunks stay in place while a document is re-ingested; do not serve them.
            .where(Document.status == "ready")
            .order_by(distance)
            .limit(top_k)
        )
        if embedding_model is not None:
            # After a change of embedding model, chunks not yet re-ingested hold vectors from
            # the old model. They are left to keyword search until they are re-embedded. The
            # iterative scan above keeps looking past them, so top_k is still filled.
            stmt = stmt.where(DocumentChunk.embedding_model == embedding_model)
        hits: list[SearchHit] = []
        for chunk, title, dist in (await session.execute(stmt)).all():
            score = 1.0 - float(dist)
            if score < min_score:
                break  # ordered by distance, so every later row scores lower
            hits.append(_hit(chunk, title, score))
        return hits

    async def keyword_search(
        self, session: AsyncSession, query: str, *, top_k: int
    ) -> list[SearchHit]:
        terms = keyword_query(query)
        if terms is None:
            return []
        tsquery = func.websearch_to_tsquery("english", terms)
        # Normalization 1 divides by 1 + log(length), so a long chunk does not win only by
        # repeating a common word.
        rank = func.ts_rank_cd(DocumentChunk.content_tsv, tsquery, 1)
        stmt = (
            select(DocumentChunk, Document.title, rank.label("rank"))
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(Document.status == "ready", DocumentChunk.content_tsv.bool_op("@@")(tsquery))
            .order_by(rank.desc(), DocumentChunk.id)
            .limit(top_k)
        )
        return [
            _hit(chunk, title, float(score))
            for chunk, title, score in (await session.execute(stmt)).all()
        ]


def _hit(chunk: DocumentChunk, title: str, score: float) -> SearchHit:
    return SearchHit(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        document_title=title,
        ordinal=chunk.ordinal,
        content=chunk.content,
        heading=chunk.heading,
        page=chunk.page,
        char_start=chunk.char_start,
        char_end=chunk.char_end,
        score=round(score, 6),
    )
