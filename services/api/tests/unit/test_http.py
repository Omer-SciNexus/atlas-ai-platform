"""HTTP behavior that needs no database: request ids, error shape, authn and authz gates."""

import logging
import uuid
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import Environment
from app.core.docs import SCALAR_SCRIPT_INTEGRITY, SCALAR_SCRIPT_URL
from app.core.security import JwksCache, TokenVerifier
from app.main import create_app
from tests.support import FakeIdP, make_settings

TENANT = uuid.uuid4()


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
def client(idp: FakeIdP) -> Iterator[TestClient]:
    settings = make_settings()
    app = create_app(settings)
    app.state.token_verifier = idp.verifier(settings)
    with TestClient(app) as c:
        yield c


def test_healthz_generates_request_id(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert len(resp.headers["x-request-id"]) == 32


def test_client_request_id_is_not_used_as_the_request_id(client: TestClient) -> None:
    # The request id goes into audit events, so the server always makes its own. The
    # client's value is only logged (as client_request_id).
    resp = client.get("/healthz", headers={"X-Request-ID": "trace-abc.123"})
    assert resp.headers["x-request-id"] != "trace-abc.123"
    assert len(resp.headers["x-request-id"]) == 32


def test_unsafe_request_id_is_replaced(client: TestClient) -> None:
    resp = client.get("/healthz", headers={"X-Request-ID": "bad id\r\ninjected: 1"})
    assert resp.headers["x-request-id"] != "bad id\r\ninjected: 1"
    assert len(resp.headers["x-request-id"]) == 32


def test_missing_token_is_problem_json_401(client: TestClient) -> None:
    resp = client.get("/v1/me", headers={"X-Request-ID": "req-1"})
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.headers["www-authenticate"] == "Bearer"
    body = resp.json()
    assert body["status"] == 401
    assert body["request_id"] == resp.headers["x-request-id"] != "req-1"


def test_invalid_token_is_401(client: TestClient) -> None:
    resp = client.get("/v1/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Malformed token"


def test_viewer_cannot_read_audit_log(client: TestClient, idp: FakeIdP) -> None:
    token = idp.token(tenant_id=TENANT, roles=["viewer"])
    resp = client.get("/v1/audit-events", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403
    assert resp.json()["detail"] == "Missing permission: audit:read"


def test_unhandled_error_keeps_request_id_in_header_and_log(idp: FakeIdP) -> None:
    settings = make_settings()
    app = create_app(settings)
    app.state.token_verifier = idp.verifier(settings)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = Capture()
    logging.getLogger().addHandler(handler)
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            resp = c.get("/boom", headers={"X-Request-ID": "req-boom"})
    finally:
        logging.getLogger().removeHandler(handler)

    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith("application/problem+json")
    request_id = resp.headers["x-request-id"]
    assert request_id != "req-boom"
    body = resp.json()
    assert body["request_id"] == request_id
    assert "secret internal detail" not in resp.text
    error_logs = [r for r in records if "unhandled_error" in r]
    assert error_logs
    # The server's id joins the log to the response; the client's id is logged beside it.
    assert request_id in error_logs[0]
    assert "req-boom" in error_logs[0]


def test_identity_provider_outage_is_503_not_401() -> None:
    async def failing_fetch() -> dict[str, object]:
        raise httpx.ConnectError("idp down")

    settings = make_settings()
    app = create_app(settings)
    app.state.token_verifier = TokenVerifier(settings, JwksCache(failing_fetch, ttl_seconds=600))
    token = FakeIdP().token(tenant_id=TENANT)
    with TestClient(app) as c:
        resp = c.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 503
    assert resp.headers["retry-after"] == "5"
    assert resp.json()["detail"] == "Signing keys unavailable"


def test_docs_page_loads_the_pinned_reference_script(client: TestClient) -> None:
    resp = client.get("/docs")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert f'src="{SCALAR_SCRIPT_URL}" integrity="{SCALAR_SCRIPT_INTEGRITY}"' in resp.text
    assert '"url": "/openapi.json"' in resp.text
    assert "/docs" not in client.get("/openapi.json").json()["paths"]


def test_docs_page_is_not_served_in_production() -> None:
    settings = make_settings(
        env=Environment.PRODUCTION,
        log_json=True,
        database_url="postgresql+asyncpg://app:s3cret@db/atlas",
        migration_database_url="postgresql+asyncpg://owner:s3cret@db/atlas",
        embedding_provider="voyage",
        voyage_api_key="test-key",
    )
    with TestClient(create_app(settings)) as c:
        assert c.get("/docs").status_code == 404


def test_ask_requires_authentication(client: TestClient) -> None:
    assert client.post("/v1/ask", json={"question": "hi"}).status_code == 401


def test_viewer_cannot_upload_documents(client: TestClient, idp: FakeIdP) -> None:
    token = idp.token(tenant_id=TENANT, roles=["viewer"])
    resp = client.post(
        "/v1/documents",
        files={"file": ("a.txt", b"hello", "text/plain")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == "Missing permission: documents:write"


def test_readiness_reports_redis_as_disabled_when_it_is_not_configured(idp: FakeIdP) -> None:
    # One-container hosting runs without Redis (docs/adr/0017); that must not fail readiness.
    settings = make_settings(redis_url="")
    app = create_app(settings)
    app.state.token_verifier = idp.verifier(settings)
    with TestClient(app) as c:
        body = c.get("/readyz").json()
    assert body["checks"]["redis"] == "disabled"


def test_readiness_reports_an_unreachable_redis_as_an_error(client: TestClient) -> None:
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["checks"]["redis"] == "error"
