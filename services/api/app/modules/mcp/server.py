"""Atlas as an MCP server, at ``/mcp`` (streamable HTTP).

Any MCP client (Claude Desktop, an IDE, another agent) can search the tenant's documents,
get cited answers, and ask questions of the analytics data, with the caller's own identity:

- Every request needs the same bearer token as the REST API. ``McpAuth`` verifies it with the
  API's token verifier and refuses the request with 401 otherwise (503 when the identity
  provider's keys cannot be loaded, as for the REST API).
- Each tool checks the caller's permission, and every query runs in a session bound to the
  caller's tenant, so row-level security applies exactly as for the REST API. A tenant that
  is not provisioned or is suspended is refused, with the same check the REST API uses.
- Only read tools are offered. Actions that leave Atlas stay in the web app's approval flow.
- Expected failures (missing permission, suspended tenant, rate limit) are raised as the
  SDK's ``ToolError``, so the client sees the reason. Anything else shows only a generic error.

The reasons are in docs/adr/0014.
"""

import contextvars
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.db import TenantInactiveError, ensure_tenant_active, tenant_session
from app.core.errors import problem
from app.core.rbac import Permission, has_permission
from app.core.security import (
    AuthError,
    IdentityProviderUnavailableError,
    Principal,
    TokenVerifier,
)
from app.modules.analytics import service as analytics
from app.modules.audit import service as audit
from app.modules.documents.models import Document
from app.modules.gateway.chat import ModelError
from app.modules.gateway.gateway import CallContext, Gateway, GatewayLimitError
from app.modules.guardrails import injection
from app.modules.llm.answers import AnswerGenerationError
from app.modules.rag import service as rag
from app.modules.retrieval.service import RetrievalConfig, Retriever

log = structlog.get_logger(__name__)

_principal: contextvars.ContextVar[Principal | None] = contextvars.ContextVar(
    "mcp_principal", default=None
)


class McpToolError(ToolError):
    """An expected tool failure. The SDK returns its message to the client as the tool's
    result (``isError``); other exceptions reach the client only as a generic error."""


class McpAuth:
    """Bearer-token check in front of the MCP app. Stores the principal for the tools."""

    def __init__(self, app: ASGIApp, state: Any) -> None:
        self.app = app
        self.state = state  # the FastAPI app.state, filled in at startup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        verifier: TokenVerifier = self.state.token_verifier
        try:
            if scheme.lower() != "bearer" or not token:
                raise AuthError("Missing bearer token")
            principal = await verifier.verify(token)
        except IdentityProviderUnavailableError as exc:
            # Not the caller's fault: the token may be fine. A 503 tells clients to retry
            # instead of dropping their credentials.
            response = problem(request, 503, str(exc), headers={"Retry-After": "5"})
            await response(scope, receive, send)
            return
        except AuthError as exc:
            response = problem(request, 401, str(exc), headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        reset = _principal.set(principal)
        structlog.contextvars.bind_contextvars(
            tenant_id=str(principal.tenant_id), user=principal.subject, role=principal.role.value
        )
        # The MCP app has one endpoint. It is reached as /mcp and as /mcp/; give it the path
        # it expects either way, so no client gets a redirect on POST.
        inner = {**scope, "path": "/", "raw_path": b"/"}
        try:
            await self.app(inner, receive, send)
        finally:
            _principal.reset(reset)


def _caller(permission: Permission) -> Principal:
    principal = _principal.get()
    if principal is None:
        raise McpToolError("Not authenticated")
    if not has_permission(principal.role, permission):
        raise McpToolError(f"Missing permission: {permission.value}")
    return principal


@asynccontextmanager
async def _tenant_session(state: Any, principal: Principal) -> AsyncIterator[AsyncSession]:
    """A transaction bound to the caller's tenant, refused when the tenant is not active."""
    async with tenant_session(state.sessionmaker, principal.tenant_id, principal.subject) as s:
        try:
            await ensure_tenant_active(s)
        except TenantInactiveError as exc:
            raise McpToolError(str(exc)) from None
        yield s


async def _admit(gateway: Gateway, ctx: CallContext, *, search: bool = False) -> None:
    try:
        if search:
            await gateway.admit_search(ctx)
        else:
            await gateway.admit(ctx)
    except GatewayLimitError as exc:
        raise McpToolError(f"{exc} Retry in {exc.retry_after} seconds.") from None


def build_mcp(state: Any) -> MCPServer:
    """The MCP server. ``state`` is the FastAPI app.state, read when a tool is called."""
    server = MCPServer(
        name="atlas",
        title="Atlas",
        instructions=(
            "Atlas holds one organization's documents and banking data. Use search_documents "
            "or ask_documents for policies, reports and procedures (answers come with quotes "
            "from the sources), and query_analytics for numbers about customers, accounts "
            "and transactions."
        ),
    )

    @server.tool()
    async def list_documents(limit: int = 50) -> list[dict[str, Any]]:
        """The organization's documents that are ready to search, newest first."""
        principal = _caller(Permission.DOCUMENTS_READ)
        async with _tenant_session(state, principal) as session:
            rows = await session.scalars(
                select(Document)
                .where(Document.status == "ready")
                .order_by(Document.created_at.desc())
                .limit(max(1, min(limit, 200)))
            )
            return [
                {
                    "id": str(d.id),
                    "title": d.title,
                    "filename": d.filename,
                    "chunks": d.chunk_count,
                    "uploaded": d.created_at.isoformat(),
                }
                for d in rows.all()
            ]

    @server.tool()
    async def search_documents(query: str, top_k: int = 6) -> list[dict[str, Any]]:
        """Passages from the organization's documents that best match the query. No model call."""
        principal = _caller(Permission.DOCUMENTS_READ)
        retriever: Retriever = state.retriever
        settings = state.settings
        # The same per-user search limit as POST /v1/search: each search costs an embedding.
        await _admit(
            state.gateway,
            CallContext(principal.tenant_id, principal.subject, "search"),
            search=True,
        )
        # A connection is held only while the searches run, not during the embedding call.
        found = await retriever.retrieve_in(
            lambda: _tenant_session(state, principal),
            query[:2000],
            RetrievalConfig(
                mode=settings.retrieval_mode,
                top_k=max(1, min(top_k, 20)),
                candidates=settings.retrieval_candidates,
                min_score=settings.retrieval_min_score,
            ),
        )
        return [
            {k: v for k, v in rag.source_payload(i, h).items() if k != "chunk_id"}
            for i, h in enumerate(found.hits)
        ]

    @server.tool()
    async def ask_documents(question: str) -> dict[str, Any]:
        """An answer from the organization's documents, with the exact quote behind each claim."""
        principal = _caller(Permission.DOCUMENTS_READ)
        question = question[:4000]  # the REST API's limit
        gateway: Gateway = state.gateway
        ctx = CallContext(principal.tenant_id, principal.subject, "answer")
        generator = gateway.answers(ctx)
        if generator is None:
            raise McpToolError("Answers are not configured on this server")
        settings = state.settings
        await _admit(gateway, ctx)
        # A connection is held only while the searches run, not during the embedding call.
        found = await state.retriever.retrieve_in(
            lambda: _tenant_session(state, principal),
            question,
            RetrievalConfig(
                mode=settings.retrieval_mode,
                top_k=settings.retrieval_top_k,
                candidates=settings.retrieval_candidates,
                min_score=settings.retrieval_min_score,
            ),
        )
        # The same guardrails as POST /v1/ask: passages that look like injection are
        # flagged or dropped, and the question gets an injection score in the audit log.
        hits, suspicious = rag.guard_passages(found.hits, drop=settings.injection_action == "drop")
        async with _tenant_session(state, principal) as session:
            await audit.record(
                session,
                principal,
                "rag.asked",
                details={
                    "via": "mcp",
                    "question_chars": len(question),
                    "chunk_ids": [str(h.chunk_id) for h in hits],
                    "reranked": found.reranked,
                    "suspicious_chunk_ids": [str(h.chunk_id) for h in suspicious],
                    "question_injection_score": injection.scan(question).score,
                },
            )
        try:
            answer = await rag.collect_answer(rag.answer_events(generator, question, hits))
        except (AnswerGenerationError, ModelError) as exc:
            raise McpToolError(str(exc)) from None
        return {
            "answer": answer.text,
            "grounded": bool(answer.done.get("grounded")),
            "citations": [
                {"document": c["document_title"], "page": c["page"], "quote": c["cited_text"]}
                for s in answer.segments
                for c in s.citations
            ],
        }

    @server.tool()
    async def query_analytics(question: str) -> dict[str, Any]:
        """Answer a question about customers, accounts and transactions with a checked SQL query."""
        principal = _caller(Permission.ANALYTICS_QUERY)
        question = question[:1000]  # the REST API's limit
        gateway: Gateway = state.gateway
        ctx = CallContext(principal.tenant_id, principal.subject, "sql")
        # The tenant check in a transaction of its own: no connection is held while the
        # model writes SQL.
        async with _tenant_session(state, principal):
            pass
        await _admit(gateway, ctx)
        settings = state.settings
        try:
            result = await analytics.answer_question(
                gateway,
                ctx,
                state.sessionmaker,
                question,
                max_rows=settings.analytics_max_rows,
                timeout_ms=settings.analytics_statement_timeout_ms,
            )
        except analytics.AnalyticsError as exc:
            async with tenant_session(state.sessionmaker, principal.tenant_id) as session:
                await audit.record(
                    session,
                    principal,
                    "analytics.failed",
                    details={"via": "mcp", "question_chars": len(question)},
                )
            raise McpToolError(str(exc)) from None
        except (ModelError, GatewayLimitError) as exc:
            raise McpToolError(str(exc)) from None
        async with tenant_session(state.sessionmaker, principal.tenant_id) as session:
            await audit.record(
                session,
                principal,
                "analytics.queried",
                details=analytics.audit_details(result, via="mcp"),
            )
        return {
            "sql": result.sql,
            "explanation": result.explanation,
            "columns": result.columns,
            "rows": result.rows,
            "truncated": result.truncated,
        }

    return server


def mcp_app(server: MCPServer, state: Any) -> tuple[ASGIApp, Starlette]:
    """The ASGI app to mount, and the inner Starlette app (its lifespan must run)."""
    inner = server.streamable_http_app(
        streamable_http_path="/",
        # One request, one JSON reply: no server-side session state, so any instance (or a
        # restarted one) can serve any request.
        stateless_http=True,
        json_response=True,
        # Host checks protect unauthenticated local servers from DNS rebinding. Every
        # request here needs a bearer token, which a rebinding page cannot have.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return McpAuth(inner, state), inner
