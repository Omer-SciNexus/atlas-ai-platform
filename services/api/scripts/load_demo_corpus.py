"""Load the demo documents (services/api/evals/corpus) into the Acme Financial demo tenant.

Run after migrations and seed.py:  uv run python scripts/load_demo_corpus.py
Idempotent: a document that is already loaded is skipped. Uses the configured embedder, so
with ATLAS_EMBEDDING_PROVIDER=voyage the documents get real embeddings.
"""

import asyncio

import httpx

import app.db.registry  # noqa: F401  (loads every model)
from app.core.config import get_settings
from app.core.db import create_engine, create_sessionmaker
from app.modules.analytics.demo_data import ACME
from app.modules.documents.blobs import create_blob_store
from app.modules.llm.embeddings import create_embedder
from app.modules.retrieval.store import PgVectorStore
from evals.corpus import corpus_files, load_file


async def main() -> None:
    settings = get_settings()
    tenant_id = ACME[0]
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)
    try:
        async with httpx.AsyncClient() as http:
            embedder = create_embedder(settings, http)
            for path in corpus_files():
                loaded = await load_file(
                    path,
                    tenant_id=tenant_id,
                    sessionmaker=sessionmaker,
                    settings=settings,
                    embedder=embedder,
                    store=PgVectorStore(),
                    blobs=create_blob_store(settings, sessionmaker),
                )
                state = "loaded" if loaded.created else "already there"
                print(f"{path.name}: {state} ({loaded.chunks} chunks)")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
