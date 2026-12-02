import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
import redis.asyncio as redis
import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.routing import Route

from app import worker
from app.core.config import Settings, get_settings
from app.core.db import create_engine, create_sessionmaker
from app.core.docs import register_docs
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.security import JwksCache, TokenVerifier, http_jwks_fetcher
from app.modules.agents.router import router as agents_router
from app.modules.analytics.router import router as analytics_router
from app.modules.audit.router import router as audit_router
from app.modules.conversations.router import router as conversations_router
from app.modules.documents.blobs import create_blob_store
from app.modules.documents.router import router as documents_router
from app.modules.gateway.factory import counter_store, create_gateway
from app.modules.gateway.gateway import Gateway, UsageRecorder
from app.modules.gateway.router import register_gateway_errors
from app.modules.gateway.router import router as usage_router
from app.modules.health.router import router as health_router
from app.modules.llm.embeddings import create_embedder
from app.modules.mcp.server import build_mcp, mcp_app
from app.modules.rag.router import router as rag_router
from app.modules.retrieval.rerank import create_reranker
from app.modules.retrieval.service import Retriever
from app.modules.retrieval.store import PgVectorStore
from app.modules.tenants.router import router as identity_router

VERSION = "0.1.0"
# Request bodies other than document uploads (JSON, MCP messages) are far smaller than this.
MAX_BODY_BYTES = 1024 * 1024
log = structlog.get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        http = httpx.AsyncClient()
        sessionmaker = create_sessionmaker(engine)
        app.state.settings = settings
        app.state.engine = engine
        app.state.sessionmaker = sessionmaker
        app.state.redis = (
            redis.from_url(settings.redis_url.get_secret_value()) if settings.redis_url else None
        )
        app.state.http = http
        app.state.vector_store = PgVectorStore()
        # Tests may install their own parts (a local key set, a scripted model, a temporary
        # blob directory) before startup; anything already set is kept.
        if not hasattr(app.state, "token_verifier"):
            jwks = JwksCache(
                http_jwks_fetcher(settings.jwks_url, http), settings.oidc_jwks_cache_seconds
            )
            app.state.token_verifier = TokenVerifier(settings, jwks)
        if not hasattr(app.state, "blob_store"):
            app.state.blob_store = create_blob_store(settings, sessionmaker)
        if not hasattr(app.state, "embedder"):
            app.state.embedder = create_embedder(settings, http)
        if not hasattr(app.state, "reranker"):
            app.state.reranker = create_reranker(settings, http)
        app.state.retriever = Retriever(
            app.state.embedder, app.state.vector_store, app.state.reranker
        )
        if not hasattr(app.state, "gateway"):
            app.state.gateway = _gateway(app, settings, sessionmaker, http)
        gateway: Gateway = app.state.gateway
        log.info(
            "startup",
            env=settings.env.value,
            version=VERSION,
            embedding_model=app.state.embedder.model,
            reranker=app.state.reranker.model if app.state.reranker else None,
            retrieval_mode=settings.retrieval_mode,
            models=gateway.models,
            redis=app.state.redis is not None,
            mcp=mcp_server is not None,
            embedded_worker=settings.embedded_worker,
        )
        stop_worker = asyncio.Event()
        worker_task: asyncio.Task[None] | None = None
        try:
            async with AsyncExitStack() as stack:
                if mcp_server is not None:
                    await stack.enter_async_context(mcp_server.session_manager.run())
                if settings.embedded_worker:
                    # One-container hosting: the ingestion worker runs in this process.
                    # run_embedded logs a crash as it happens and restarts the worker.
                    worker_task = asyncio.create_task(worker.run_embedded(settings, stop_worker))
                yield
        finally:
            stop_worker.set()
            if worker_task is not None:
                await worker_task
            await gateway.aclose()  # the Claude SDK client, when configured
            await http.aclose()
            if app.state.redis is not None:
                await app.state.redis.aclose()
            await engine.dispose()
            log.info("shutdown")

    app = FastAPI(
        title="Atlas API",
        description=(
            "Multi-tenant enterprise AI knowledge and agent platform.\n\n"
            "Every `/v1` endpoint needs a bearer token from the identity provider. "
            "Paste one under **Authentication** to send requests from this page."
        ),
        version=VERSION,
        lifespan=lifespan,
        # The reference page is served by register_docs below, not by the bundled Swagger UI.
        docs_url=None,
        redoc_url=None,
    )
    # Innermost, so a 413 still gets CORS, security headers and a request id. An upload may be
    # as large as max_upload_bytes plus room for the multipart framing and the title field;
    # every other endpoint takes small JSON.
    app.add_middleware(
        BodySizeLimitMiddleware,
        default_limit=MAX_BODY_BYTES,
        limits={("POST", "/v1/documents"): settings.max_upload_bytes + MAX_BODY_BYTES},
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_production)
    # Added last so it is the outermost middleware and sees every request.
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    register_gateway_errors(app)

    app.include_router(health_router)
    app.include_router(identity_router)
    app.include_router(audit_router)
    app.include_router(documents_router)
    app.include_router(rag_router)
    app.include_router(conversations_router)
    app.include_router(usage_router)
    app.include_router(analytics_router)
    app.include_router(agents_router)
    # MCP clients reach the same data through /mcp; its tools read app.state when called.
    mcp_server = build_mcp(app.state) if settings.mcp_enabled else None
    if mcp_server is not None:
        mcp_asgi, _ = mcp_app(mcp_server, app.state)
        # Both /mcp and /mcp/ are served, without a redirect: MCP clients POST, and a
        # redirect behind a TLS proxy could point at http://.
        app.router.routes.append(Route("/mcp", mcp_asgi, methods=["GET", "POST", "DELETE"]))
        app.mount("/mcp", mcp_asgi)
    if not settings.is_production:
        register_docs(app)
    return app


def _gateway(
    app: FastAPI,
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
) -> Gateway:
    """The gateway from settings, or around the parts a test installed."""
    if hasattr(app.state, "answer_generator") or hasattr(app.state, "chat_routes"):
        generator = getattr(app.state, "answer_generator", None)
        return Gateway(
            settings=settings,
            counters=counter_store(app.state.redis),
            usage=UsageRecorder(sessionmaker),
            routes=getattr(app.state, "chat_routes", {}),
            answer_chain=[("scripted", generator)] if generator is not None else [],
        )
    return create_gateway(
        settings, sessionmaker=sessionmaker, http=http, redis_client=app.state.redis
    )


app = create_app()
