"""The integration test environment: the real app on the test database, a fake identity
provider, a scripted model, and an in-process ingestion worker. The fixtures are loaded by
conftest.py, so every integration test module can use ``env`` and ``make_env``."""

import asyncio
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.db import create_engine, create_sessionmaker
from app.main import create_app
from app.modules.documents.blobs import create_blob_store
from app.modules.gateway.chat import ChatModel
from app.modules.ingestion.pipeline import IngestionDeps, process_next_job
from app.modules.llm.embeddings import Embedder, HashEmbedder
from app.modules.retrieval.store import PgVectorStore
from tests.integration.ids import TENANT_A, DbUrls
from tests.support import FakeIdP, ScriptedAnswerGenerator, make_settings

MAX_UPLOAD = 200_000


@dataclass
class Env:
    client: TestClient
    idp: FakeIdP
    settings: Settings
    blob_dir: Path
    generator: ScriptedAnswerGenerator
    db_urls: DbUrls

    def auth(self, tenant: uuid.UUID = TENANT_A, role: str = "editor") -> dict[str, str]:
        token = self.idp.token(sub=f"{role}-{tenant.hex[:6]}", tenant_id=tenant, roles=[role])
        return {"Authorization": f"Bearer {token}"}

    def upload(
        self,
        content: bytes | str,
        filename: str = "notes.md",
        *,
        tenant: uuid.UUID = TENANT_A,
        title: str | None = None,
    ) -> Any:
        data = content.encode() if isinstance(content, str) else content
        return self.client.post(
            "/v1/documents",
            files={"file": (filename, data, "application/octet-stream")},
            data={"title": title} if title else None,
            headers=self.auth(tenant),
        )

    def document(self, document_id: str, tenant: uuid.UUID = TENANT_A) -> dict[str, Any]:
        resp = self.client.get(f"/v1/documents/{document_id}", headers=self.auth(tenant))
        assert resp.status_code == 200, resp.text
        body: dict[str, Any] = resp.json()
        return body

    def run_worker(self, embedder: Embedder | None = None, *, max_jobs: int = 50) -> int:
        """Process queued jobs the way the worker process does. Returns how many ran."""

        async def drain() -> int:
            # Its own engine: the app's engine belongs to the test client's event loop.
            engine = create_engine(self.settings)
            sessionmaker = create_sessionmaker(engine)
            deps = IngestionDeps(
                settings=self.settings,
                sessionmaker=sessionmaker,
                blobs=create_blob_store(self.settings, sessionmaker),
                embedder=embedder or HashEmbedder(),
                vectors=PgVectorStore(),
            )
            try:
                count = 0
                while count < max_jobs and await process_next_job(deps):
                    count += 1
                return count
            finally:
                await engine.dispose()

        return asyncio.run(drain())

    def sql(self, query: str, *args: Any) -> list[asyncpg.Record]:
        """Run SQL as the owner role, to set up or inspect state the API does not expose."""

        async def run() -> list[asyncpg.Record]:
            conn = await asyncpg.connect(self.db_urls.owner_raw)
            try:
                rows: list[asyncpg.Record] = await conn.fetch(query, *args)
                return rows
            finally:
                await conn.close()

        return asyncio.run(run())


@pytest.fixture
def make_env(db_urls: DbUrls, tmp_path: Path) -> Iterator[Callable[..., Env]]:
    clients: list[TestClient] = []

    def build(
        *,
        with_model: bool = True,
        generator: ScriptedAnswerGenerator | None = None,
        chat: ChatModel | None = None,
        **overrides: Any,
    ) -> Env:
        values: dict[str, Any] = {
            "database_url": db_urls.app,
            "blob_dir": tmp_path / "blobs",
            "max_upload_bytes": MAX_UPLOAD,
            "worker_poll_seconds": 0.05,
            # Small chunks, so a three-section test document becomes three chunks.
            "chunk_size_chars": 200,
            "chunk_overlap_chars": 40,
            # No Redis in tests: counters stay in the process.
            "redis_url": "",
        }
        values.update(overrides)
        settings = make_settings(**values)
        idp = FakeIdP()
        generator = generator or ScriptedAnswerGenerator()
        app = create_app(settings)
        app.state.token_verifier = idp.verifier(settings)
        app.state.answer_generator = generator if with_model else None
        if chat is not None:
            app.state.chat_routes = {"default": [chat], "fast": [chat]}
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return Env(client, idp, settings, tmp_path / "blobs", generator, db_urls)

    yield build
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def env(make_env: Callable[..., Env]) -> Env:
    return make_env()


def _unique(word: str = "zircon") -> str:
    """A made-up word no other test's documents contain, so searches are unambiguous."""
    return f"{word}{uuid.uuid4().hex[:10]}"


def _report(token: str) -> str:
    return (
        "# Annual report\n\n"
        "General remarks about the year and the conditions the bank operated in.\n\n"
        f"## Capital\n\nThe {token} ratio was 13.1 percent at year end. "
        "It was above the regulatory minimum.\n\n"
        "## Outlook\n\nManagement expects stable deposits next year.\n"
    )
