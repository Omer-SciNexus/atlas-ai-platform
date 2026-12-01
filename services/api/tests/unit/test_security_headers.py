"""Hardening headers on API responses."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import Environment
from app.main import create_app
from tests.support import FakeIdP, make_settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = make_settings()
    app = create_app(settings)
    app.state.token_verifier = FakeIdP().verifier(settings)

    @app.get("/v1/probe-cache")
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(app) as c:
        yield c


def test_json_responses_get_a_strict_csp_and_base_headers(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.headers["content-security-policy"].startswith("default-src 'none'")
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "strict-transport-security" not in resp.headers
    assert "cache-control" not in resp.headers  # only /v1 responses


def test_docs_page_has_no_csp_so_its_script_runs(client: TestClient) -> None:
    resp = client.get("/docs")
    assert resp.status_code == 200
    assert "content-security-policy" not in resp.headers
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_v1_responses_are_not_stored(client: TestClient) -> None:
    assert client.get("/v1/me").headers["cache-control"] == "no-store"
    assert client.get("/v1/probe-cache").headers["cache-control"] == "no-store"


def test_headers_are_not_duplicated(client: TestClient) -> None:
    resp = client.get("/healthz")
    names = [name.lower() for name in resp.headers]
    assert names.count("x-content-type-options") == 1
    assert names.count("content-security-policy") == 1


def test_hsts_in_production() -> None:
    settings = make_settings(
        env=Environment.PRODUCTION,
        log_json=True,
        database_url="postgresql+asyncpg://app:s3cret@db/atlas",
        migration_database_url="postgresql+asyncpg://owner:s3cret@db/atlas",
        embedding_provider="voyage",
        voyage_api_key="test-key",
    )
    with TestClient(create_app(settings)) as c:
        resp = c.get("/healthz")
    assert resp.headers["strict-transport-security"].startswith("max-age=")
