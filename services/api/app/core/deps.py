"""FastAPI dependencies shared by every module.

``CurrentPrincipal`` authenticates the caller; ``require(permission)`` authorizes them;
``TenantSession`` gives a database session already bound to the caller's tenant, so a
handler cannot forget the tenant filter: row-level security applies it in Postgres. It also
refuses tenants that are not provisioned or are suspended, so every tenant-scoped endpoint
gets that check, not only ``/v1/me``.

``TenantSession`` holds one connection for the whole handler. Handlers that wait for a model
(agents, analytics) use ``ShortTenantSessions`` instead: the same tenant check, then short
transactions opened only around the database work (see ``app.core.db``).
"""

from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Annotated, Any

import structlog
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import TenantInactiveError, ensure_tenant_active, tenant_session
from app.core.rbac import Permission, has_permission
from app.core.security import (
    AuthError,
    IdentityProviderUnavailableError,
    Principal,
    TokenVerifier,
)

_bearer = HTTPBearer(auto_error=False)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("Missing bearer token")
    verifier: TokenVerifier = request.app.state.token_verifier
    try:
        principal = await verifier.verify(credentials.credentials)
    except IdentityProviderUnavailableError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, str(exc), headers={"Retry-After": "5"}
        ) from None
    except AuthError as exc:
        raise _unauthorized(str(exc)) from None

    structlog.contextvars.bind_contextvars(
        tenant_id=str(principal.tenant_id), user=principal.subject, role=principal.role.value
    )
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require(permission: Permission) -> Callable[..., Coroutine[Any, Any, Principal]]:
    async def check(principal: CurrentPrincipal) -> Principal:
        if not has_permission(principal.role, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {permission.value}",
            )
        return principal

    return check


async def _check_tenant(session: AsyncSession) -> None:
    try:
        await ensure_tenant_active(session)
    except TenantInactiveError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None


async def get_tenant_session(
    request: Request, principal: CurrentPrincipal
) -> AsyncIterator[AsyncSession]:
    async with tenant_session(
        request.app.state.sessionmaker, principal.tenant_id, principal.subject
    ) as session:
        await _check_tenant(session)
        yield session


# scope="function" commits (or rolls back) when the handler returns, *before* the response is
# sent. With the default "request" scope the commit runs after the client already got a 2xx,
# so a failed commit would silently lose the write.
TenantSession = Annotated[AsyncSession, Depends(get_tenant_session, scope="function")]


@dataclass(frozen=True, slots=True)
class TenantDb:
    """Opens short transactions bound to the caller's tenant (and user).

    For handlers that call a model: ``async with db.session() as session:`` around each piece
    of database work, so no connection is held while the model is thinking.
    """

    sessionmaker: async_sessionmaker[AsyncSession]
    principal: Principal

    def session(self) -> AbstractAsyncContextManager[AsyncSession]:
        return tenant_session(self.sessionmaker, self.principal.tenant_id, self.principal.subject)


async def get_tenant_db(request: Request, principal: CurrentPrincipal) -> TenantDb:
    db = TenantDb(request.app.state.sessionmaker, principal)
    # The tenant check, in a transaction of its own that ends before the handler runs.
    async with db.session() as session:
        await _check_tenant(session)
    return db


ShortTenantSessions = Annotated[TenantDb, Depends(get_tenant_db)]
