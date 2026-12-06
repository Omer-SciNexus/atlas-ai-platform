"""The ingestion pipeline: claim a job, then parse, chunk, embed and store one document.

Jobs are rows in Postgres, claimed with ``FOR UPDATE SKIP LOCKED`` so several workers can
run without taking the same job. The queue lives in the same database as the documents, so
"document row created" and "job queued" commit together (see docs/adr/0005).

No database transaction is held open while the file is parsed or the embedding API is
called. Those steps can take many seconds, and a transaction open that long would pin a
connection and block vacuum.

A worker owns a job only while the row is still ``running`` with the attempt number it
claimed. Every later write to the job checks both (a fence). A job whose lock expired can
be taken over by another worker, which raises the attempt number; the first worker's
writes then match no row, and it stops without touching the document.
"""

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import tenant_session
from app.modules.audit import service as audit
from app.modules.documents.blobs import BlobNotFoundError, BlobStore, blob_key
from app.modules.documents.models import Document
from app.modules.guardrails import injection
from app.modules.ingestion.chunker import Chunk, chunk_blocks
from app.modules.ingestion.parsers import (
    Block,
    DocumentParseError,
    UnsupportedFileTypeError,
    parse,
)
from app.modules.llm.embeddings import Embedder
from app.modules.retrieval.store import ChunkRecord, VectorStore

log = structlog.get_logger(__name__)

WORKER_ACTOR = "ingestion-worker"
# A healthy parse of a large PDF takes seconds. A file that takes longer than this is
# treated as unreadable (for example a PDF built to make the parser loop).
PARSE_TIMEOUT_SECONDS = 120.0
# Jobs of a suspended tenant wait this long before the tenant is checked again.
SUSPENDED_TENANT_RECHECK_SECONDS = 3600


@dataclass(frozen=True, slots=True)
class IngestionDeps:
    settings: Settings
    sessionmaker: async_sessionmaker[AsyncSession]
    blobs: BlobStore
    embedder: Embedder
    vectors: VectorStore


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    id: int
    tenant_id: UUID
    document_id: UUID
    attempts: int


class PermanentIngestionError(Exception):
    """Retrying cannot help. The message is shown to the user on the document."""


class TenantNotActiveError(Exception):
    """The job's tenant is suspended. The job waits; it is not counted as an attempt."""


class JobLostError(Exception):
    """This worker no longer owns the job: another worker took it over, or it was deleted."""


# Pick the oldest due job that no other worker holds, and mark it running. Ordered like the
# partial index ix_ingestion_jobs_queue (run_after, id), so the scan stops at the first row.
_CLAIM_QUEUED = text(
    """
    UPDATE ingestion_jobs
       SET status = 'running', locked_at = now(), attempts = attempts + 1
     WHERE id = (
            SELECT id
              FROM ingestion_jobs
             WHERE status = 'queued' AND run_after <= now()
             ORDER BY run_after, id
               FOR UPDATE SKIP LOCKED
             LIMIT 1
           )
    RETURNING id, tenant_id, document_id, attempts
    """
)

# A job still "running" past the lock timeout belonged to a worker that died; take it over.
# Uses the partial index ix_ingestion_jobs_stale (locked_at, id), so finished jobs are never
# read. FOR UPDATE re-checks the condition on the latest row, so a lock refreshed by a live
# worker a moment ago is not taken.
_CLAIM_STALE = text(
    """
    UPDATE ingestion_jobs
       SET status = 'running', locked_at = now(), attempts = attempts + 1
     WHERE id = (
            SELECT id
              FROM ingestion_jobs
             WHERE status = 'running'
               AND locked_at < now() - make_interval(secs => :timeout)
             ORDER BY locked_at, id
               FOR UPDATE SKIP LOCKED
             LIMIT 1
           )
    RETURNING id, tenant_id, document_id, attempts
    """
)

# The fenced writes. Each returns the id only while this worker still owns the job.
_HEARTBEAT = text(
    "UPDATE ingestion_jobs SET locked_at = now() "
    "WHERE id = :id AND status = 'running' AND attempts = :attempts RETURNING id"
)
_FINISH = text(
    "UPDATE ingestion_jobs SET status = :status, last_error = :error, "
    "locked_at = NULL, finished_at = now() "
    "WHERE id = :id AND status = 'running' AND attempts = :attempts RETURNING id"
)
# ``refund`` gives the attempt back when the job only waits (suspended tenant). The fence
# stays safe: after a takeover every later claim has a higher number than the old owner's.
_REQUEUE = text(
    "UPDATE ingestion_jobs SET status = 'queued', last_error = :error, locked_at = NULL, "
    "run_after = now() + make_interval(secs => :delay), attempts = attempts - :refund "
    "WHERE id = :id AND status = 'running' AND attempts = :attempts RETURNING id"
)


async def claim_job(deps: IngestionDeps) -> ClaimedJob | None:
    async with deps.sessionmaker() as session, session.begin():
        # Stale jobs first: they are rare and have already waited the whole lock timeout.
        # Checked second, they would wait for as long as new uploads keep the queue busy.
        row = (
            await session.execute(
                _CLAIM_STALE, {"timeout": deps.settings.ingestion_lock_timeout_seconds}
            )
        ).first()
        if row is None:
            row = (await session.execute(_CLAIM_QUEUED)).first()
    if row is None:
        return None
    return ClaimedJob(row.id, row.tenant_id, row.document_id, row.attempts)


async def _fenced(
    session: AsyncSession, statement: TextClause, job: ClaimedJob, **params: Any
) -> None:
    """Run a fenced job update. Raises JobLostError when the job is no longer ours."""
    row = (
        await session.execute(statement, {"id": job.id, "attempts": job.attempts, **params})
    ).first()
    if row is None:
        raise JobLostError


async def _finish_job(deps: IngestionDeps, job: ClaimedJob, *, status: str) -> None:
    async with deps.sessionmaker() as session, session.begin():
        await _fenced(session, _FINISH, job, status=status, error=None)


async def _requeue_job(
    deps: IngestionDeps, job: ClaimedJob, *, error: str, delay_seconds: int, refund: bool
) -> None:
    async with deps.sessionmaker() as session, session.begin():
        await _fenced(
            session,
            _REQUEUE,
            job,
            error=error,
            delay=delay_seconds,
            refund=1 if refund else 0,
        )


async def _fail_job(deps: IngestionDeps, job: ClaimedJob, *, message: str, error: str) -> None:
    """Mark the job and its document failed, in one transaction and only if the job is ours."""
    async with tenant_session(deps.sessionmaker, job.tenant_id) as session:
        # The document is locked before the job, in the same order as a delete (which
        # removes the document and, by cascade, its job). The opposite order could deadlock.
        document = await session.get(Document, job.document_id, with_for_update=True)
        await _fenced(session, _FINISH, job, status="failed", error=error)
        if document is not None:
            document.status = "failed"
            document.error = message
            await audit.record_system(
                session,
                job.tenant_id,
                WORKER_ACTOR,
                "document.ingestion_failed",
                resource_type="document",
                resource_id=str(job.document_id),
                details={"error": message, "attempts": job.attempts},
            )


async def _keep_lock(deps: IngestionDeps, job: ClaimedJob) -> None:
    """Refresh the job's lock while it runs, so a long but healthy job is not taken over.

    Runs beside the job until it is cancelled. If the job turns out to be lost, it stops; the
    job's own final write is fenced too, so it will store nothing.
    """
    interval = max(deps.settings.ingestion_lock_timeout_seconds / 3, 1.0)
    while True:
        await asyncio.sleep(interval)
        try:
            async with deps.sessionmaker() as session, session.begin():
                await _fenced(session, _HEARTBEAT, job)
        except JobLostError:
            log.warning("ingestion.lock_lost")
            return
        except Exception:
            # For example the database restarted. Try again at the next beat.
            log.warning("ingestion.heartbeat_failed", exc_info=True)


async def _start_document(deps: IngestionDeps, job: ClaimedJob) -> Document | None:
    """Check the tenant may ingest, then mark the document as processing."""
    async with tenant_session(deps.sessionmaker, job.tenant_id) as session:
        # The job table has no row-level security, but tenants does: with the job's tenant
        # bound, this reads that tenant's row and nothing else. The WHERE clause says so too.
        tenant_status = (
            await session.execute(
                text("SELECT status FROM tenants WHERE id = :tenant_id"),
                {"tenant_id": job.tenant_id},
            )
        ).scalar()
        if tenant_status != "active":
            raise TenantNotActiveError
        document = await session.get(Document, job.document_id, with_for_update=True)
        if document is not None:
            document.status = "processing"
            document.error = None
        return document


async def _parse(data: bytes, mime_type: str, *, limit_seconds: float) -> list[Block]:
    try:
        # Parsing a large PDF is CPU work; keep it off the event loop.
        return await asyncio.wait_for(asyncio.to_thread(parse, data, mime_type), limit_seconds)
    except TimeoutError:
        # wait_for stops waiting, but Python cannot stop a thread: the parse keeps running in
        # the background until it ends on its own, and its result is thrown away.
        log.warning("ingestion.parse_timeout", limit_seconds=limit_seconds)
        raise PermanentIngestionError("The file took too long to read") from None
    except (DocumentParseError, UnsupportedFileTypeError) as exc:
        raise PermanentIngestionError(str(exc)) from None


def _embedding_input(title: str, chunk: Chunk) -> str:
    """Give the embedding model the context a reader would have.

    A chunk like "It rose 12% over the prior year." says nothing on its own. With the
    document title and section heading in front, its vector lands near the right questions.
    Only the vector uses this text; the stored chunk content stays the exact source text.
    """
    return "\n".join(part for part in (title, chunk.heading, chunk.content) if part)


async def ingest_document(deps: IngestionDeps, job: ClaimedJob) -> int | None:
    """Run the pipeline for one document and finish its job.

    Returns the chunk count, or None if the document was deleted. Raises JobLostError,
    without storing anything, when another worker took the job over in the meantime.
    """
    document = await _start_document(deps, job)
    if document is None:
        return None
    title, mime_type = document.title, document.mime_type

    try:
        data = await deps.blobs.get(blob_key(job.tenant_id, job.document_id))
    except BlobNotFoundError:
        raise PermanentIngestionError("The uploaded file is missing from storage") from None

    blocks = await _parse(data, mime_type, limit_seconds=PARSE_TIMEOUT_SECONDS)

    # Characters a reader cannot see are a way to hide instructions from people while a
    # model still reads them. Removed before chunking, so offsets and highlights agree.
    blocks = [
        Block(injection.strip_invisible(b.text), b.heading, b.page)
        for b in blocks
        if injection.strip_invisible(b.text).strip()
    ]
    chunks = chunk_blocks(
        blocks, size=deps.settings.chunk_size_chars, overlap=deps.settings.chunk_overlap_chars
    )
    embeddings = await deps.embedder.embed_documents([_embedding_input(title, c) for c in chunks])
    records = [
        ChunkRecord(c.ordinal, c.content, c.heading, c.page, c.char_start, c.char_end, e)
        for c, e in zip(chunks, embeddings, strict=True)
    ]

    async with tenant_session(deps.sessionmaker, job.tenant_id) as session:
        # Lock the row: if the user deleted the document while we worked, stop here.
        document = await session.get(Document, job.document_id, with_for_update=True)
        if document is None:
            return None
        # In the same transaction as the chunks: if the job is no longer ours, the error
        # rolls everything back and the document is left to the worker that owns it now.
        await _fenced(session, _FINISH, job, status="done", error=None)
        await deps.vectors.replace_document(
            session,
            tenant_id=job.tenant_id,
            document_id=job.document_id,
            embedding_model=deps.embedder.model,
            records=records,
        )
        document.status = "ready"
        document.error = None
        document.chunk_count = len(records)
        suspicious = [(c.ordinal, injection.scan(c.content)) for c in chunks]
        suspicious = [(o, s) for o, s in suspicious if s.suspicious]
        if suspicious:
            # Shown to admins in the audit log; at question time these passages are marked
            # for the model or left out (ATLAS_INJECTION_ACTION).
            await audit.record_system(
                session,
                job.tenant_id,
                WORKER_ACTOR,
                "document.injection_suspected",
                resource_type="document",
                resource_id=str(job.document_id),
                details={
                    "chunks": [o for o, _ in suspicious][:50],
                    "reasons": sorted({r for _, s in suspicious for r in s.reasons}),
                },
            )
        await audit.record_system(
            session,
            job.tenant_id,
            WORKER_ACTOR,
            "document.ingested",
            resource_type="document",
            resource_id=str(job.document_id),
            details={"chunks": len(records), "embedding_model": deps.embedder.model},
        )
    return len(records)


async def _run_attempt(deps: IngestionDeps, job: ClaimedJob) -> None:
    try:
        if job.attempts > deps.settings.ingestion_max_attempts:
            # Only reachable when workers keep dying mid-job (the job is taken over each
            # time the lock expires). Stop here, or it would be taken over forever.
            raise PermanentIngestionError("Ingestion did not finish; the file may be too large")
        chunk_count = await ingest_document(deps, job)
    except JobLostError:
        raise
    except TenantNotActiveError:
        # Not a failure of the file: the job waits and runs once the tenant is active again.
        log.info("ingestion.tenant_not_active", recheck_seconds=SUSPENDED_TENANT_RECHECK_SECONDS)
        await _requeue_job(
            deps,
            job,
            error="TenantNotActive",
            delay_seconds=SUSPENDED_TENANT_RECHECK_SECONDS,
            refund=True,
        )
    except PermanentIngestionError as exc:
        log.warning("ingestion.failed", reason=str(exc))
        await _fail_job(deps, job, message=str(exc), error=type(exc).__name__)
    except Exception as exc:
        error = type(exc).__name__
        if job.attempts >= deps.settings.ingestion_max_attempts:
            log.exception("ingestion.failed", attempts=job.attempts)
            message = f"Ingestion failed after {job.attempts} attempts"
            await _fail_job(deps, job, message=message, error=error)
        else:
            log.warning("ingestion.retry", error=error, attempts=job.attempts)
            delay_seconds = min(5 * 2**job.attempts, 300)
            await _requeue_job(deps, job, error=error, delay_seconds=delay_seconds, refund=False)
    else:
        if chunk_count is None:
            # The document was deleted, and its job row with it. If the row is still there
            # (the job names a tenant that does not own the document), close it.
            with contextlib.suppress(JobLostError):
                await _finish_job(deps, job, status="done")
            log.info("ingestion.skipped", reason="document not found")
        else:
            log.info("ingestion.done", chunks=chunk_count)


async def run_job(deps: IngestionDeps, job: ClaimedJob) -> None:
    structlog.contextvars.bind_contextvars(
        job_id=job.id, tenant_id=str(job.tenant_id), document_id=str(job.document_id)
    )
    heartbeat = asyncio.create_task(_keep_lock(deps, job))
    try:
        await _run_attempt(deps, job)
    except JobLostError:
        # Another worker took the job over after our lock expired. It owns the document
        # now; nothing of this attempt was written.
        log.warning("ingestion.job_lost", attempts=job.attempts)
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        structlog.contextvars.unbind_contextvars("job_id", "tenant_id", "document_id")


async def process_next_job(deps: IngestionDeps) -> bool:
    """Claim and run one job. Returns False when the queue is empty."""
    job = await claim_job(deps)
    if job is None:
        return False
    await run_job(deps, job)
    return True
