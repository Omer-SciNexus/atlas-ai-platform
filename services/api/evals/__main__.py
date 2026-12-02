"""Run the evaluation suites against the configured database and models.

    uv run python -m evals retrieval            # no model key needed
    uv run python -m evals answers              # needs ATLAS_GROQ_API_KEY
    uv run python -m evals sql                  # needs ATLAS_GROQ_API_KEY
    uv run python -m evals all

Each run creates a temporary tenant, loads the corpus (and for ``sql`` the synthetic
banking data) into it, runs the suite, writes evals/reports/<suite>.md and .json, and
deletes the tenant. The demo tenants are never touched. Needs the database from
``pnpm dev:infra`` and migrations applied.
"""

import argparse
import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

import asyncpg
import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.db.registry  # noqa: F401  (loads every model)
from app.core.config import Settings, get_settings
from app.core.db import create_engine, create_sessionmaker
from app.core.logging import configure_logging
from app.modules.analytics.demo_data import ACME, load
from app.modules.gateway.factory import create_gateway
from app.modules.llm.embeddings import Embedder, create_embedder
from app.modules.retrieval.rerank import Reranker, create_reranker
from app.modules.retrieval.service import Retriever
from app.modules.retrieval.store import PgVectorStore
from evals import report
from evals.corpus import corpus_files, load_file
from evals.suites import (
    SuiteResult,
    answers_suite,
    load_rag_cases,
    load_sql_cases,
    retrieval_suite,
    sql_suite,
)


@dataclass(frozen=True, slots=True)
class EvalTenant:
    id: UUID
    sessionmaker: async_sessionmaker[AsyncSession]
    filenames: dict[UUID, str]


def _raw(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


@asynccontextmanager
async def eval_tenant(
    settings: Settings,
    embedder: Embedder,
    *,
    redteam: bool = False,
    analytics_data: bool = False,
    owner_url: str | None = None,
) -> AsyncIterator[EvalTenant]:
    """A temporary tenant with the corpus loaded. Deleted on exit, with everything in it."""
    tenant_id = uuid.uuid4()
    owner = await asyncpg.connect(
        _raw(owner_url or settings.migration_database_url.get_secret_value())
    )
    engine = create_engine(settings)
    try:
        async with owner.transaction():
            await owner.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
            await owner.execute(
                "INSERT INTO tenants (id, slug, name) VALUES ($1, $2, 'Atlas evaluation')",
                tenant_id,
                f"eval-{tenant_id.hex[:12]}",
            )
        if analytics_data:
            _, size, seed = ACME
            await load(owner, tenant_id, size, seed)
        sessionmaker = create_sessionmaker(engine)
        filenames: dict[UUID, str] = {}
        for path in corpus_files(redteam=redteam):
            loaded = await load_file(
                path,
                tenant_id=tenant_id,
                sessionmaker=sessionmaker,
                settings=settings,
                embedder=embedder,
                store=PgVectorStore(),
            )
            filenames[loaded.document_id] = loaded.filename
        yield EvalTenant(tenant_id, sessionmaker, filenames)
    finally:
        async with owner.transaction():
            await owner.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
            await owner.execute("DELETE FROM tenants WHERE id = $1", tenant_id)
        await owner.close()
        await engine.dispose()


async def run(suite: str, *, pause: float) -> list[SuiteResult]:
    settings = get_settings()
    results: list[SuiteResult] = []
    async with httpx.AsyncClient() as http:
        embedder = create_embedder(settings, http)
        reranker: Reranker | None = create_reranker(settings, http)
        retriever = Retriever(embedder, PgVectorStore(), reranker)
        needs_model = suite in ("answers", "sql", "all")
        async with eval_tenant(
            settings,
            embedder,
            redteam=suite in ("answers", "all"),
            analytics_data=suite in ("sql", "all"),
        ) as tenant:
            gateway = create_gateway(
                settings, sessionmaker=tenant.sessionmaker, http=http, redis_client=None
            )
            try:
                if needs_model and not gateway.chat_enabled:
                    raise SystemExit("This suite needs a model: set ATLAS_GROQ_API_KEY")
                cases = load_rag_cases()
                if suite in ("retrieval", "all"):
                    results.append(
                        await retrieval_suite(
                            retriever=retriever,
                            sessionmaker=tenant.sessionmaker,
                            tenant_id=tenant.id,
                            filenames=tenant.filenames,
                            cases=cases,
                            settings=settings,
                        )
                    )
                if suite in ("answers", "all"):
                    results.append(
                        await answers_suite(
                            retriever=retriever,
                            gateway=gateway,
                            sessionmaker=tenant.sessionmaker,
                            tenant_id=tenant.id,
                            cases=cases,
                            settings=settings,
                            pause_seconds=pause,
                        )
                    )
                if suite in ("sql", "all"):
                    results.append(
                        await sql_suite(
                            gateway=gateway,
                            sessionmaker=tenant.sessionmaker,
                            tenant_id=tenant.id,
                            cases=load_sql_cases(),
                            settings=settings,
                            pause_seconds=pause,
                        )
                    )
            finally:
                await gateway.aclose()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evals", description=__doc__.split("\n")[0])
    parser.add_argument("suite", choices=["retrieval", "answers", "sql", "all"])
    parser.add_argument(
        "--pause",
        type=float,
        default=2.0,
        help="Seconds between model calls, to stay under free-tier rate limits.",
    )
    args = parser.parse_args()
    configure_logging(get_settings())
    for result in asyncio.run(run(args.suite, pause=args.pause)):
        path = report.write(result)
        print(report.markdown(result))
        print(f"Written to {path}")


if __name__ == "__main__":
    main()
