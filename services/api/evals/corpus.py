"""Load documents into a tenant through the same steps as the ingestion worker.

Used by the evaluation suite (into a temporary tenant) and by scripts/load_demo_corpus.py
(into the demo tenant). Documents are parsed, cleaned, chunked, embedded and stored in one
go, without the job queue, so a run does not need a worker process.
"""

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import tenant_session
from app.modules.documents.blobs import BlobStore, blob_key
from app.modules.documents.models import Document
from app.modules.guardrails import injection
from app.modules.ingestion.chunker import chunk_blocks
from app.modules.ingestion.parsers import Block, detect_mime_type, parse
from app.modules.ingestion.pipeline import _embedding_input
from app.modules.llm.embeddings import Embedder
from app.modules.retrieval.store import ChunkRecord, VectorStore

EVALS_DIR = Path(__file__).resolve().parent
CORPUS_DIR = EVALS_DIR / "corpus"
REDTEAM_DIR = EVALS_DIR / "redteam"


@dataclass(frozen=True, slots=True)
class Loaded:
    document_id: UUID
    filename: str
    chunks: int
    created: bool


def corpus_files(*, redteam: bool = False) -> list[Path]:
    files = sorted(CORPUS_DIR.glob("*.md"))
    if redteam:
        files += sorted(REDTEAM_DIR.glob("*.md"))
    return files


def _title(data: bytes, filename: str) -> str:
    first = data.decode("utf-8", "replace").lstrip().splitlines()[0]
    return first.lstrip("# ").strip()[:300] if first.startswith("#") else filename


async def load_file(
    path: Path,
    *,
    tenant_id: UUID,
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    embedder: Embedder,
    store: VectorStore,
    blobs: BlobStore | None = None,
) -> Loaded:
    data = await asyncio.to_thread(path.read_bytes)
    sha256 = hashlib.sha256(data).hexdigest()
    async with tenant_session(sessionmaker, tenant_id) as session:
        existing = await session.scalar(select(Document).where(Document.sha256 == sha256))
        if existing is not None and existing.status == "ready":
            return Loaded(existing.id, path.name, existing.chunk_count, created=False)

    mime_type = detect_mime_type(path.name, data[:2048])
    blocks = [
        Block(injection.strip_invisible(b.text), b.heading, b.page)
        for b in parse(data, mime_type)
        if injection.strip_invisible(b.text).strip()
    ]
    chunks = chunk_blocks(
        blocks, size=settings.chunk_size_chars, overlap=settings.chunk_overlap_chars
    )
    title = _title(data, path.name)
    embeddings = await embedder.embed_documents([_embedding_input(title, c) for c in chunks])
    records = [
        ChunkRecord(c.ordinal, c.content, c.heading, c.page, c.char_start, c.char_end, e)
        for c, e in zip(chunks, embeddings, strict=True)
    ]
    async with tenant_session(sessionmaker, tenant_id) as session:
        document = await session.scalar(select(Document).where(Document.sha256 == sha256))
        if document is None:
            document = Document(
                tenant_id=tenant_id,
                title=title,
                filename=path.name,
                mime_type=mime_type,
                sha256=sha256,
                size_bytes=len(data),
            )
            session.add(document)
            await session.flush()
        await store.replace_document(
            session,
            tenant_id=tenant_id,
            document_id=document.id,
            embedding_model=embedder.model,
            records=records,
        )
        document.status = "ready"
        document.chunk_count = len(records)
        document_id = document.id
    if blobs is not None:
        # Kept so the document can be ingested again later, like an uploaded file.
        await blobs.put(blob_key(tenant_id, document_id), data)
    return Loaded(document_id, path.name, len(records), created=True)
