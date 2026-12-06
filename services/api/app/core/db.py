"""Database engine and tenant-scoped sessions.

Tenant isolation is enforced by PostgreSQL row-level security. Each request runs in one
transaction that first calls ``set_config('app.tenant_id', <id>, true)``; the ``true`` makes it
transaction-local (``SET LOCAL``), so the value can never leak to the next request that reuses
the pooled connection. Policies read it through the ``app_current_tenant()`` SQL function.

Keep transactions short. A handler that calls a model or another service must not hold a
session open while it waits: every such call would keep a pooled connection busy, and a few
dozen slow requests would use up the pool. Open a short ``tenant_session`` before and after
the call instead. ``idle_in_transaction_session_timeout`` makes Postgres end a transaction
that was left open by mistake.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def create_engine(settings: Settings, *, url: str | None = None) -> AsyncEngine:
    return create_async_engine(
        url or settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        connect_args={
            "server_settings": {
                "application_name": settings.service_name,
                "statement_timeout": str(settings.db_statement_timeout_ms),
                "idle_in_transaction_session_timeout": str(
                    settings.db_idle_in_transaction_timeout_ms
                ),
            }
        },
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def set_tenant(session: AsyncSession, tenant_id: UUID, user_sub: str | None = None) -> None:
    """Bind the transaction to a tenant and, for API requests, to the calling user.

    ``app.user_sub`` is read by the policies of tables that are private to one person
    (conversations). Background work leaves it unset, so it sees none of those rows.
    """
    await session.execute(
        text(
            "SELECT set_config('app.tenant_id', :tenant_id, true), "
            "set_config('app.user_sub', :user_sub, true)"
        ),
        {"tenant_id": str(tenant_id), "user_sub": user_sub or ""},
    )


@asynccontextmanager
async def tenant_session(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: UUID,
    user_sub: str | None = None,
) -> AsyncIterator[AsyncSession]:
    """One transaction bound to one tenant. Commits on success, rolls back on error."""
    async with sessionmaker() as session, session.begin():
        await set_tenant(session, tenant_id, user_sub)
        yield session


class TenantInactiveError(Exception):
    """The tenant has no row (not provisioned) or is suspended. The message is safe to show."""


async def ensure_tenant_active(session: AsyncSession) -> None:
    """Refuse a tenant that is not provisioned or is suspended.

    Every entry point that serves a tenant's data calls this (REST dependencies, MCP tools),
    so a suspended tenant is refused everywhere, not only on some endpoints.
    """
    # RLS already limits `tenants` to the session's own row. The WHERE clause names it too,
    # so the check stays right even for a role that is not subject to RLS.
    row = (
        await session.execute(
            text(
                "SELECT status FROM tenants "
                "WHERE id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
            )
        )
    ).first()
    if row is None:
        raise TenantInactiveError("Tenant is not provisioned")
    if row[0] != "active":
        raise TenantInactiveError("Tenant is suspended")


@asynccontextmanager
async def active_tenant_session(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: UUID,
    user_sub: str | None = None,
) -> AsyncIterator[AsyncSession]:
    """``tenant_session`` that first raises ``TenantInactiveError`` for an inactive tenant."""
    async with tenant_session(sessionmaker, tenant_id, user_sub) as session:
        await ensure_tenant_active(session)
        yield session
