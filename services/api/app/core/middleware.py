"""Pure-ASGI request context middleware.

Written as raw ASGI (not BaseHTTPMiddleware) so it adds no overhead and works with the
streaming (SSE) responses the chat endpoints will use.

It also turns unhandled exceptions into the problem+json 500. That cannot live in an app-level
``Exception`` handler: Starlette runs those in ``ServerErrorMiddleware``, which sits *outside*
this middleware, so the response would miss the ``X-Request-ID`` header and the error log
would miss the request context.
"""

import re
import time
import uuid

import structlog
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import problem

REQUEST_ID_HEADER = b"x-request-id"
# Accept a caller's request id only if it is short and safe to log.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

log = structlog.get_logger("atlas.http")


def _incoming_request_id(scope: Scope) -> str:
    for name, value in scope.get("headers", []):
        if name == REQUEST_ID_HEADER:
            candidate = bytes(value).decode("latin-1")
            if _SAFE_REQUEST_ID.match(candidate):
                return candidate
            break
    return uuid.uuid4().hex


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _incoming_request_id(scope)
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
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
