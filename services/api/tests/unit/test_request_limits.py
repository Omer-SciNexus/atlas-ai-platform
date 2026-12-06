"""Request body limits, and the request id the server makes for every request.

Bodies are limited before anything reads them, so a client without a valid token cannot make
the API read (or spool to disk) a huge body: FastAPI reads the body before it runs the
endpoint's dependencies, authentication included.
"""

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from app.core.middleware import BodySizeLimitMiddleware
from app.main import MAX_BODY_BYTES, create_app
from tests.support import FakeIdP, make_settings

MB = 1024 * 1024
UPLOAD_LIMIT = 2 * MB


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = make_settings(max_upload_bytes=UPLOAD_LIMIT)
    app = create_app(settings)
    app.state.token_verifier = FakeIdP().verifier(settings)
    with TestClient(app) as c:
        yield c


def _assert_413(resp: Any) -> None:
    assert resp.status_code == 413, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["status"] == 413
    assert "limit" in body["detail"]
    # Still an ordinary API response: a request id and the security headers.
    assert body["request_id"] == resp.headers["x-request-id"]
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_a_declared_length_over_the_limit_is_refused_before_authentication(
    client: TestClient,
) -> None:
    # No token at all: the size is checked first, so the body is never read.
    resp = client.post(
        "/v1/agents/runs",
        content=b"x" * (MAX_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )
    _assert_413(resp)


def test_a_chunked_body_is_counted_as_it_arrives(client: TestClient) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(3):
            yield b"x" * (MAX_BODY_BYTES // 2)

    resp = client.post(
        "/v1/analytics/query", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert "content-length" not in {k.lower() for k in resp.request.headers}
    _assert_413(resp)


def test_mcp_bodies_are_limited_too(client: TestClient) -> None:
    resp = client.post("/mcp/", content=b"x" * (MAX_BODY_BYTES + 1))
    _assert_413(resp)


def test_small_bodies_pass(client: TestClient) -> None:
    resp = client.post("/v1/agents/runs", json={"goal": "hello"})
    assert resp.status_code == 401  # reached authentication


def test_uploads_may_be_as_large_as_the_upload_limit(client: TestClient) -> None:
    files = {"file": ("big.txt", b"a" * UPLOAD_LIMIT, "text/plain")}
    resp = client.post("/v1/documents", files=files)
    assert resp.status_code == 401  # not refused for its size


def test_uploads_over_the_upload_limit_are_refused(client: TestClient) -> None:
    files = {"file": ("big.txt", b"a" * (UPLOAD_LIMIT + MAX_BODY_BYTES + 1), "text/plain")}
    resp = client.post("/v1/documents", files=files)
    _assert_413(resp)


def test_the_upload_limit_applies_only_to_creating_documents() -> None:
    middleware = BodySizeLimitMiddleware(
        app=None,  # type: ignore[arg-type]
        default_limit=10,
        limits={("POST", "/v1/documents"): 1000},
    )
    assert middleware.limit_for("POST", "/v1/documents") == 1000
    assert middleware.limit_for("post", "/v1/documents/") == 1000
    assert middleware.limit_for("PUT", "/v1/documents") == 10
    assert middleware.limit_for("POST", "/v1/documents/abc") == 10


async def test_a_body_within_the_limit_reaches_the_app_unchanged() -> None:
    received: list[bytes] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            received.append(message.get("body", b""))
            if not message.get("more_body"):
                break

    messages: list[Message] = [
        {"type": "http.request", "body": b"abc", "more_body": True},
        {"type": "http.request", "body": b"de", "more_body": False},
    ]

    async def receive() -> Message:
        return messages.pop(0)

    async def send(message: Message) -> None:
        raise AssertionError("nothing is sent")

    middleware = BodySizeLimitMiddleware(app, default_limit=5)
    await middleware({"type": "http", "method": "POST", "path": "/x", "headers": []}, receive, send)
    assert received == [b"abc", b"de"]


# ---- Request ids ---------------------------------------------------------------------------


def _logged(client: TestClient, header: str) -> tuple[str, list[str]]:
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = Capture()
    logging.getLogger().addHandler(handler)
    previous = logging.getLogger("atlas.http").level
    logging.getLogger("atlas.http").setLevel(logging.INFO)
    try:
        resp = client.get("/v1/me", headers={"X-Request-ID": header})
    finally:
        logging.getLogger().removeHandler(handler)
        logging.getLogger("atlas.http").setLevel(previous)
    return resp.headers["x-request-id"], [r for r in records if "http.request" in r]


def test_a_safe_client_request_id_is_logged_beside_the_servers(client: TestClient) -> None:
    request_id, lines = _logged(client, "trace-abc.123")
    assert request_id != "trace-abc.123"
    assert lines
    assert request_id in lines[0]
    assert "client_request_id" in lines[0]
    assert "trace-abc.123" in lines[0]


def test_an_unsafe_client_request_id_is_not_logged(client: TestClient) -> None:
    _, lines = _logged(client, "x" * 65)
    assert lines
    assert "client_request_id" not in lines[0]
