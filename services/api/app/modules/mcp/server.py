"""Atlas as an MCP server, at ``/mcp`` (streamable HTTP).

Any MCP client (Claude Desktop, an IDE, another agent) can search the tenant's documents,
get cited answers, and ask questions of the analytics data, with the caller's own identity:

- Every request needs the same bearer token as the REST API. ``McpAuth`` verifies it with the
  API's token verifier and refuses the request with 401 otherwise.
- Each tool checks the caller's permission, and every query runs in a session bound to the
  caller's tenant, so row-level security applies exactly as for the REST API.
- Only read tools are offered. Actions that leave Atlas stay in the web app's approval flow.

The reasons are in docs/adr/0014.
"""

import contextvars
from typing import Any

import structlog
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import select
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.db import tenant_session
from app.core.errors import problem
from app.core.rbac import Permission, has_permission
from app.core.security import AuthError, Principal, TokenVerifier
from app.modules.analytics import service as analytics
from app.modules.audit import service as audit
from app.modules.documents.models import Document
from app.modules.gateway.gateway import CallContext, Gateway
from app.modules.rag import service as rag
from app.modules.retrieval.service import RetrievalConfig, Retriever

log = structlog.get_logger(__name__)

_principal: contextvars.ContextVar[Principal | None] = contextvars.ContextVar(
    "mcp_principal", default=None
)


class McpToolError(Exception):
    pass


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
        async with tenant_session(state.sessionmaker, principal.tenant_id) as session:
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
        async with tenant_session(state.sessionmaker, principal.tenant_id) as session:
            found = await retriever.retrieve(
                session,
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
        gateway: Gateway = state.gateway
        ctx = CallContext(principal.tenant_id, principal.subject, "answer")
        generator = gateway.answers(ctx)
        if generator is None:
            raise McpToolError("Answers are not configured on this server")
        await gateway.admit(ctx)
        settings = state.settings
        async with tenant_session(state.sessionmaker, principal.tenant_id) as session:
            found = await state.retriever.retrieve(
                session,
                question[:4000],
                RetrievalConfig(
                    mode=settings.retrieval_mode,
                    top_k=settings.retrieval_top_k,
                    candidates=settings.retrieval_candidates,
                    min_score=settings.retrieval_min_score,
                ),
            )
            hits, _ = rag.guard_passages(found.hits, drop=settings.injection_action == "drop")
            await audit.record(
                session,
                principal,
                "rag.asked",
                details={
                    "via": "mcp",
                    "question_chars": len(question),
                    "chunk_ids": [str(h.chunk_id) for h in hits],
                },
            )
        answer = await rag.collect_answer(rag.answer_events(generator, question, hits))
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
        gateway: Gateway = state.gateway
        ctx = CallContext(principal.tenant_id, principal.subject, "sql")
        await gateway.admit(ctx)
        settings = state.settings
        try:
            result = await analytics.answer_question(
                gateway,
                ctx,
                state.sessionmaker,
                question[:1000],
                max_rows=settings.analytics_max_rows,
                timeout_ms=settings.analytics_statement_timeout_ms,
            )
        except analytics.AnalyticsError as exc:
            raise McpToolError(str(exc)) from None
        async with tenant_session(state.sessionmaker, principal.tenant_id) as session:
            await audit.record(
                session,
                principal,
                "analytics.queried",
                details={"via": "mcp", "sql": result.sql, "rows": len(result.rows)},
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
