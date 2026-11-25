"""Real Postgres (pgvector image) via testcontainers, migrated with Alembic, roles as in prod.

The container starts once per test session. Tests that need it are marked ``integration``
and are skipped automatically when Docker is not available.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tests.integration.ids import (
    TENANT_A,
    TENANT_B,
    TENANT_EMPTY,
    TENANT_SUSPENDED,
    DbUrls,
)

API_ROOT = Path(__file__).resolve().parents[2]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "integration" in item.path.parts:
            item.add_marker(pytest.mark.integration)


def _docker_available() -> bool:
    try:
        import docker

        docker.from_env().ping()
    except Exception:
        return False
    return True


async def _bootstrap(raw_owner_url: str) -> None:
    conn = await asyncpg.connect(raw_owner_url)
    try:
        await conn.execute((API_ROOT / "scripts" / "db_roles.sql").read_text())
    finally:
        await conn.close()


async def _seed_tenants(raw_owner_url: str) -> None:
    conn = await asyncpg.connect(raw_owner_url)
    try:
        await conn.executemany(
            "INSERT INTO tenants (id, slug, name, status) VALUES ($1, $2, $3, $4)",
            [
                (TENANT_A, "acme", "Acme Financial", "active"),
                (TENANT_B, "globex", "Globex Retail", "active"),
                (TENANT_SUSPENDED, "initech", "Initech", "suspended"),
                (TENANT_EMPTY, "hooli", "Hooli", "active"),
            ],
        )
    finally:
        await conn.close()


def _prepare(urls: DbUrls) -> None:
    asyncio.run(_bootstrap(urls.owner_raw))
    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = urls.owner
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    asyncio.run(_seed_tenants(urls.owner_raw))


@contextmanager
def _existing_server(server_url: str) -> Iterator[DbUrls]:
    """A fresh database on a Postgres server that is already running.

    Set ATLAS_TEST_POSTGRES_URL (a superuser URL, for example
    postgresql://atlas:atlas@localhost:55432/atlas) to skip starting a container per run.
    The database is created for this session and dropped at the end.
    """
    base = server_url.rsplit("/", 1)[0]
    name = f"atlas_test_{uuid.uuid4().hex[:10]}"

    async def admin(sql: str) -> None:
        conn = await asyncpg.connect(server_url)
        try:
            await conn.execute(sql)
        finally:
            await conn.close()

    asyncio.run(admin(f'CREATE DATABASE "{name}"'))
    owner_raw = f"{base}/{name}"
    creds_host = base.split("://", 1)[1].split("@", 1)[1]
    try:
        yield DbUrls(
            owner=owner_raw.replace("postgresql://", "postgresql+asyncpg://"),
            app=f"postgresql+asyncpg://atlas_app:atlas_app@{creds_host}/{name}",
            owner_raw=owner_raw,
        )
    finally:
        asyncio.run(admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture(scope="session")
def db_urls() -> Iterator[DbUrls]:
    server_url = os.environ.get("ATLAS_TEST_POSTGRES_URL")
    if server_url:
        with _existing_server(server_url) as urls:
            _prepare(urls)
            yield urls
        return

    if not _docker_available():
        pytest.skip("Docker is not available; start Docker to run integration tests")

    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        "pgvector/pgvector:pg16", username="atlas", password="atlas", dbname="atlas"
    ) as pg:
        host, port = pg.get_container_host_ip(), pg.get_exposed_port(5432)
        urls = DbUrls(
            owner=f"postgresql+asyncpg://atlas:atlas@{host}:{port}/atlas",
            app=f"postgresql+asyncpg://atlas_app:atlas_app@{host}:{port}/atlas",
            owner_raw=f"postgresql://atlas:atlas@{host}:{port}/atlas",
        )
        _prepare(urls)
        yield urls


@pytest.fixture
async def app_engine(db_urls: DbUrls) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(db_urls.app, pool_size=1, max_overflow=0)
    yield engine
    await engine.dispose()


@pytest.fixture
async def owner_conn(db_urls: DbUrls) -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(db_urls.owner_raw)
    yield conn
    await conn.close()


# The shared app environment. Imported here so every module in this package can use the
# fixtures without importing them itself.
from tests.integration.environment import env, make_env  # noqa: E402, F401
