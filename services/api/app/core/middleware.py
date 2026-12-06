"""Pure-ASGI request context middleware.

Written as raw ASGI (not BaseHTTPMiddleware) so it adds no overhead and works with the
streaming (SSE) responses the chat endpoints will use.

It also turns unhandled exceptions into the problem+json 500. That cannot live in an app-level
``Exception`` handler: Starlette runs those in ``ServerErrorMiddleware``, which sits *outside*
this middleware, so the response would miss the ``X-Request-ID`` header and the error log
would miss the request context.

The request id is always made here. It is written into audit events, so a caller must not be
able to choose it (to make two requests look like one, or to point at another request). A
request id the caller sends (``X-Request-ID``) is kept as ``client_request_id`` in the logs
only, when it is short and safe to log, so a client can still find its own requests.
"""

import re
import time
import uuid

import structlog
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import problem

REQUEST_ID_HEADER = b"x-request-id"
# Keep a caller's request id (in the logs) only if it is short and safe to log.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

log = structlog.get_logger("atlas.http")


def _client_request_id(scope: Scope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == REQUEST_ID_HEADER:
            candidate = bytes(value).decode("latin-1")
            return candidate if _SAFE_REQUEST_ID.match(candidate) else None
    return None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex
        client_request_id = _client_request_id(scope)
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        if client_request_id is not None:
            structlog.contextvars.bind_contextvars(client_request_id=client_request_id)
        scope.setdefault("state", {})["request_id"] = request_id

        status_code = 500
        response_started = False
        started = time.perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = list(message.get("headers", []))
                headers.append((REQUEST_ID_HEADER, request_id.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            # Logged here, while request_id / tenant_id are still bound to the context.
            log.exception("unhandled_error", path=scope.get("path", ""))
            if response_started:
                raise  # Too late to send an error response; let the server drop the connection.
            status_code = 500
            response = problem(Request(scope), 500, "Internal server error")
            await response(scope, receive, send_with_request_id)
        finally:
            path = scope.get("path", "")
            if path not in ("/healthz", "/readyz"):
                log.info(
                    "http.request",
                    method=scope.get("method"),
                    path=path,
                    status=status_code,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )
            structlog.contextvars.clear_contextvars()


# A JSON API never needs to run scripts, load resources or be framed.
_API_CSP = b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
_BASE_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
]


class SecurityHeadersMiddleware:
    """Hardening headers on every response.

    - A strict Content-Security-Policy, except on the HTML pages the API itself serves
      (``html_paths``, the reference docs), which need their script.
    - ``Cache-Control: no-store`` on ``/v1`` responses: they carry tenant data and must not
      stay in a shared cache or the browser's disk cache.
    - HSTS when ``hsts`` is set (staging and production, which are served over HTTPS).
    """

    def __init__(
        self, app: ASGIApp, *, hsts: bool = False, html_paths: tuple[str, ...] = ("/docs",)
    ) -> None:
        self.app = app
        self.hsts = hsts
        self.html_paths = html_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                extra = list(_BASE_HEADERS)
                if not path.startswith(self.html_paths):
                    extra.append((b"content-security-policy", _API_CSP))
                if path.startswith("/v1/") and b"cache-control" not in present:
                    extra.append((b"cache-control", b"no-store"))
                if self.hsts:
                    extra.append(
                        (b"strict-transport-security", b"max-age=63072000; includeSubDomains")
                    )
                headers.extend((n, v) for n, v in extra if n not in present)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class _BodyTooLargeError(HTTPException):
    """Raised from ``receive`` once a body passes its limit.

    A Starlette ``HTTPException``, so wherever the body is being read (FastAPI's body and form
    parsing re-raise it unchanged, the MCP app lets it through) it becomes the API's
    problem+json 413, and ``BodySizeLimitMiddleware`` renders it if nothing else did.
    """

    def __init__(self, limit: int) -> None:
        super().__init__(413, f"The request body is larger than the {_size(limit)} limit")


def _size(limit: int) -> str:
    mb = limit / (1024 * 1024)
    return f"{mb:g} MB" if mb >= 1 else f"{limit} bytes"


class BodySizeLimitMiddleware:
    """Refuse request bodies over a size limit before anything reads them.

    FastAPI reads (and, for uploads, spools to disk) the whole body before the endpoint's
    dependencies run, so without this anyone could make the API read gigabytes without a
    valid token. A ``Content-Length`` over the limit is refused at once; a body without one
    (chunked) is counted as it arrives and refused as soon as it passes the limit.

    ``limits`` gives larger limits to specific endpoints, keyed by (method, path); every
    other request gets ``default_limit``.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        default_limit: int,
        limits: dict[tuple[str, str], int] | None = None,
    ) -> None:
        self.app = app
        self.default_limit = default_limit
        self.limits = {
            (method.upper(), path.rstrip("/")): limit
            for (method, path), limit in (limits or {}).items()
        }

    def limit_for(self, method: str, path: str) -> int:
        return self.limits.get((method.upper(), path.rstrip("/")), self.default_limit)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("method", ""), scope.get("path", ""))

        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    break  # the server refuses a malformed length itself
                if declared > limit:
                    await self._refuse(scope, receive, send, limit)
                    return
                break

        received = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLargeError(limit)
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLargeError:
            if response_started:
                raise
            await self._refuse(scope, receive, send, limit)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        detail = _BodyTooLargeError(limit).detail
        # Connection: close, so the server does not wait for the rest of the body.
        response = problem(Request(scope), 413, detail, headers={"Connection": "close"})
        await response(scope, receive, send)
