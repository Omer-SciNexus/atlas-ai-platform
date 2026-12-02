"""The ingestion queue against real Postgres: fenced writes, the heartbeat, the claim order
and its indexes, migration 0009, and jobs of suspended tenants."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from alembic import command
from alembic.config import Config

from app.core.db import create_engine, create_sessionmaker
from app.modules.documents.blobs import create_blob_store
from app.modules.ingestion import pipeline
from app.modules.ingestion.pipeline import IngestionDeps, claim_job, run_job
from app.modules.llm.embeddings import Embedder, EmbeddingError, HashEmbedder
from app.modules.retrieval.store import PgVectorStore
from tests.integration.environment import Env, _report, _unique
from tests.integration.ids import DbUrls

API_ROOT = Path(__file__).resolve().parents[2]
NEW_INDEXES = (
    "ix_ingestion_jobs_stale",
    "ix_ingestion_jobs_tenant_id",
    "ix_document_blobs_tenant_id",
)


@asynccontextmanager
async def _deps(env: Env, embedder: Embedder | None = None) -> AsyncIterator[IngestionDeps]:
    engine = create_engine(env.settings)
    sessionmaker = create_sessionmaker(engine)
    try:
        yield IngestionDeps(
            settings=env.settings,
            sessionmaker=sessionmaker,
            blobs=create_blob_store(env.settings, sessionmaker),
            embedder=embedder or HashEmbedder(),
            vectors=PgVectorStore(),
        )
    finally:
        await engine.dispose()


def _job(env: Env, document_id: str) -> dict[str, object]:
    row = env.sql(
        "SELECT status, attempts, last_error FROM ingestion_jobs WHERE document_id = $1",
        uuid.UUID(document_id),
    )[0]
    return dict(row)


def _stored_chunks(env: Env, document_id: str) -> int:
    count: int = env.sql(
        "SELECT count(*) AS n FROM document_chunks WHERE document_id = $1", uuid.UUID(document_id)
    )[0]["n"]
    return count


class _TakenOverEmbedder:
    """While this worker embeds, another worker takes the job over (its lock expired)."""

    model = "hash-v1"

    def __init__(self, owner_url: str, document_id: str, *, then_fail: bool = False) -> None:
        self._owner_url = owner_url
        self._document_id = uuid.UUID(document_id)
        self._then_fail = then_fail

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        conn = await asyncpg.connect(self._owner_url)
        try:
            await conn.execute(
                "UPDATE ingestion_jobs SET attempts = attempts + 1, locked_at = now() "
                "WHERE document_id = $1",
                self._document_id,
            )
        finally:
            await conn.close()
        if self._then_fail:
            raise EmbeddingError("Embedding provider unavailable")
        return await HashEmbedder().embed_documents(texts)

    async def embed_query(self, text: str) -> list[float]:
        return await HashEmbedder().embed_query(text)


def _end_as_the_new_owner(env: Env, document_id: str) -> None:
    """Close the job the way its new owner would, so no later test finds it stale."""
    env.sql(
        "UPDATE ingestion_jobs SET status = 'done', locked_at = NULL WHERE document_id = $1",
        uuid.UUID(document_id),
    )


# ---------- fencing ----------


def test_a_worker_that_lost_its_job_stores_nothing(env: Env) -> None:
    env.run_worker()
    document_id = env.upload(_report(_unique())).json()["id"]

    embedder = _TakenOverEmbedder(env.db_urls.owner_raw, document_id)
    assert env.run_worker(embedder) == 1

    # The new owner's claim is untouched, and the old owner wrote no chunks.
    assert _job(env, document_id) == {"status": "running", "attempts": 2, "last_error": None}
    assert _stored_chunks(env, document_id) == 0
    assert env.document(document_id)["status"] == "processing"
    _end_as_the_new_owner(env, document_id)


def test_a_worker_that_lost_its_job_does_not_requeue_it(env: Env) -> None:
    env.run_worker()
    document_id = env.upload(_report(_unique())).json()["id"]

    embedder = _TakenOverEmbedder(env.db_urls.owner_raw, document_id, then_fail=True)
    assert env.run_worker(embedder) == 1
    assert _job(env, document_id) == {"status": "running", "attempts": 2, "last_error": None}
    _end_as_the_new_owner(env, document_id)


def test_the_heartbeat_keeps_a_long_job_from_being_taken_over(
    make_env: Callable[..., Env],
) -> None:
    # A 2 s lock timeout: the heartbeat runs every second.
    env: Env = make_env(ingestion_lock_timeout_seconds=2)
    env.run_worker()
    document_id = env.upload(_report(_unique())).json()["id"]

    class SlowEmbedder(HashEmbedder):
        async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            await asyncio.sleep(3.5)
            return await super().embed_documents(texts)

    async def scenario() -> pipeline.ClaimedJob | None:
        async with _deps(env, SlowEmbedder()) as deps, _deps(env) as other:
            job = await claim_job(deps)
            assert job is not None
            assert str(job.document_id) == document_id
            running = asyncio.create_task(run_job(deps, job))
            await asyncio.sleep(3.0)  # past the lock timeout
            stolen = await claim_job(other)
            await running
            return stolen

    assert asyncio.run(scenario()) is None
    assert _job(env, document_id) == {"status": "done", "attempts": 1, "last_error": None}
    assert env.document(document_id)["status"] == "ready"


# ---------- claiming ----------


def test_a_stale_job_is_claimed_before_queued_ones(env: Env) -> None:
    env.run_worker()
    queued_id = env.upload(_report(_unique())).json()["id"]
    stale_id = env.upload(_report(_unique())).json()["id"]
    env.sql(
        "UPDATE ingestion_jobs SET status = 'running', attempts = 1, "
        "locked_at = now() - interval '1 hour' WHERE document_id = $1",
        uuid.UUID(stale_id),
    )

    async def first_claim() -> pipeline.ClaimedJob | None:
        async with _deps(env) as deps:
            job = await claim_job(deps)
            if job is not None:
                await run_job(deps, job)
            return job

    job = asyncio.run(first_claim())
    assert job is not None
    assert (str(job.document_id), job.attempts) == (stale_id, 2)
    assert env.run_worker() == 1
    assert env.document(queued_id)["status"] == "ready"
    assert env.document(stale_id)["status"] == "ready"


def test_claims_can_use_their_partial_indexes(db_urls: DbUrls) -> None:
    """Neither claim may read the finished job history; each has a partial index."""

    async def plans() -> tuple[str, str]:
        conn = await asyncpg.connect(db_urls.owner_raw)
        try:
            # Tiny test tables would make a sequential scan cheapest; that hides the question
            # of whether an index fits the query at all.
            await conn.execute("SET enable_seqscan = off")
            queued = await conn.fetch("EXPLAIN " + pipeline._CLAIM_QUEUED.text)
            stale = await conn.fetch(
                "EXPLAIN " + pipeline._CLAIM_STALE.text.replace(":timeout", "600")
            )
        finally:
            await conn.close()
        return (
            "\n".join(r[0] for r in queued),
            "\n".join(r[0] for r in stale),
        )

    queued_plan, stale_plan = asyncio.run(plans())
    assert "ix_ingestion_jobs_queue" in queued_plan, queued_plan
    assert "ix_ingestion_jobs_stale" in stale_plan, stale_plan


# ---------- migration 0009 ----------


def _index_names(db_urls: DbUrls) -> set[str]:
    async def fetch() -> set[str]:
        conn = await asyncpg.connect(db_urls.owner_raw)
        try:
            rows = await conn.fetch("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        finally:
            await conn.close()
        return {r["indexname"] for r in rows}

    return asyncio.run(fetch())


def test_migration_0009_adds_its_indexes_and_downgrades_cleanly(db_urls: DbUrls) -> None:
    assert set(NEW_INDEXES) <= _index_names(db_urls)

    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = db_urls.owner
    cfg.attributes["configure_logger"] = False
    command.downgrade(cfg, "0008")
    try:
        assert not set(NEW_INDEXES) & _index_names(db_urls)
    finally:
        command.upgrade(cfg, "head")
    assert set(NEW_INDEXES) <= _index_names(db_urls)


# ---------- suspended tenants ----------


def test_jobs_of_a_suspended_tenant_wait_until_it_is_active_again(env: Env) -> None:
    env.run_worker()
    tenant = uuid.uuid4()
    env.sql(
        "INSERT INTO tenants (id, slug, name) VALUES ($1, $2, 'Paused Ltd')",
        tenant,
        f"paused-{tenant.hex[:12]}",
    )
    try:
        document_id = env.upload(_report(_unique()), tenant=tenant).json()["id"]
        env.sql("UPDATE tenants SET status = 'suspended' WHERE id = $1", tenant)

        assert env.run_worker() == 1
        job = env.sql(
            "SELECT status, attempts, last_error, "
            "run_after > now() + interval '50 minutes' AS later "
            "FROM ingestion_jobs WHERE document_id = $1",
            uuid.UUID(document_id),
        )[0]
        # Waiting does not use up an attempt, and the document is not touched.
        assert dict(job) == {
            "status": "queued", "attempts": 0, "last_error": "TenantNotActive", "later": True,
        }  # fmt: skip
        status = env.sql("SELECT status FROM documents WHERE id = $1", uuid.UUID(document_id))
        assert status[0]["status"] == "pending"
        assert _stored_chunks(env, document_id) == 0
        assert env.run_worker() == 0  # not due again for an hour

        env.sql("UPDATE tenants SET status = 'active' WHERE id = $1", tenant)
        env.sql(
            "UPDATE ingestion_jobs SET run_after = now() WHERE document_id = $1",
            uuid.UUID(document_id),
        )
        assert env.run_worker() == 1
        assert env.document(document_id, tenant)["status"] == "ready"
    finally:
        # Also exercises the tenant delete cascade that the new tenant_id indexes serve.
        env.sql("DELETE FROM tenants WHERE id = $1", tenant)
