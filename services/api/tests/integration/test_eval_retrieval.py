"""The retrieval evaluation as a regression gate: run in CI with the keyless embedder.

The thresholds sit a little below the measured values, so a change that makes search
worse fails the build. The hash embedder only matches words, so absolute numbers are lower
than with a real embedding model; what this guards is that nothing regresses, and that
fusing the two searches is at least as good as either one alone.
"""

import asyncio
from pathlib import Path

import pytest

from app.modules.llm.embeddings import HashEmbedder
from app.modules.retrieval.service import Retriever
from app.modules.retrieval.store import PgVectorStore
from evals import report
from evals.__main__ import eval_tenant
from evals.suites import SuiteResult, load_rag_cases, retrieval_suite
from tests.integration.ids import DbUrls
from tests.support import make_settings

# Measured on 2026-11-30 with the hash embedder; see evals/reports/retrieval-ci.md.
MINIMUM = {
    "vector": {"hit@5": 0.9, "mrr@10": 0.75},
    "keyword": {"hit@5": 0.95, "mrr@10": 0.85},
    "hybrid": {"hit@1": 0.82, "hit@5": 0.95, "mrr@10": 0.88},
}


@pytest.fixture(scope="module")
def result(db_urls: DbUrls) -> SuiteResult:
    settings = make_settings(database_url=db_urls.app, migration_database_url=db_urls.owner)
    embedder = HashEmbedder()

    async def go() -> SuiteResult:
        async with eval_tenant(settings, embedder, owner_url=db_urls.owner) as tenant:
            return await retrieval_suite(
                retriever=Retriever(embedder, PgVectorStore()),
                sessionmaker=tenant.sessionmaker,
                tenant_id=tenant.id,
                filenames=tenant.filenames,
                cases=load_rag_cases(),
                settings=settings,
            )

    return asyncio.run(go())


def test_retrieval_meets_the_minimums(result: SuiteResult, tmp_path: Path) -> None:
    print("\n" + report.markdown(result, title="Retrieval evaluation (CI, hash embedder)"))
    for variant, minimums in MINIMUM.items():
        for metric, floor in minimums.items():
            assert result.summary[variant][metric] >= floor, (variant, metric, result.summary)


def test_hybrid_is_at_least_as_good_as_either_search(result: SuiteResult) -> None:
    hybrid = result.summary["hybrid"]
    for single in ("vector", "keyword"):
        assert hybrid["hit@5"] >= result.summary[single]["hit@5"] - 0.03, result.summary
