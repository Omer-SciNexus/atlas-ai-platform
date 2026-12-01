from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import Integer, cast, func, select

from app.core.deps import TenantSession, require
from app.core.errors import problem
from app.core.rbac import Permission
from app.modules.gateway.chat import ModelError
from app.modules.gateway.gateway import Gateway, GatewayLimitError
from app.modules.gateway.models import LlmUsage

router = APIRouter(prefix="/v1/usage", tags=["usage"])
log = structlog.get_logger(__name__)


class DayUsage(BaseModel):
    day: date
    requests: int
    errors: int
    cached: int
    input_tokens: int
    output_tokens: int


class GroupUsage(BaseModel):
    name: str
    requests: int
    tokens: int
    avg_latency_ms: int


class UsageOut(BaseModel):
    daily_token_budget: int = 0
    tokens_today: int
    days: list[DayUsage]
    by_model: list[GroupUsage]
    by_purpose: list[GroupUsage]
    models: dict[str, list[str]]


@router.get("", response_model=UsageOut, dependencies=[Depends(require(Permission.AUDIT_READ))])
async def usage(
    request: Request,
    session: TenantSession,
    days: Annotated[int, Query(ge=1, le=90)] = 14,
) -> UsageOut:
    """Model usage for the caller's tenant: per day, per model, per purpose, and the budget."""
    now = datetime.now(UTC)
    since = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    tokens = LlmUsage.input_tokens + LlmUsage.output_tokens
    day = func.date_trunc("day", LlmUsage.created_at, "UTC")

    def count_if(status: str) -> Any:
        return func.coalesce(func.sum(cast(LlmUsage.status == status, Integer)), 0)

    daily = (
        await session.execute(
            select(
                day.label("day"),
                func.count(),
                count_if("error"),
                count_if("cached"),
                func.coalesce(func.sum(LlmUsage.input_tokens), 0),
                func.coalesce(func.sum(LlmUsage.output_tokens), 0),
            )
            .where(LlmUsage.created_at >= since)
            .group_by(day)
            .order_by(day)
        )
    ).all()

    async def grouped(column: Any) -> list[GroupUsage]:
        rows = (
            await session.execute(
                select(
                    column,
                    func.count(),
                    func.coalesce(func.sum(tokens), 0),
                    func.coalesce(func.avg(LlmUsage.latency_ms), 0),
                )
                .where(LlmUsage.created_at >= since)
                .group_by(column)
                .order_by(func.sum(tokens).desc())
            )
        ).all()
        return [
            GroupUsage(name=str(n), requests=r, tokens=int(t), avg_latency_ms=round(float(lat)))
            for n, r, t, lat in rows
        ]

    today = now.date()
    days_out = [
        DayUsage(
            day=d.date(),
            requests=r,
            errors=int(e),
            cached=int(c),
            input_tokens=int(i),
            output_tokens=int(o),
        )
        for d, r, e, c, i, o in daily
    ]
    gateway: Gateway = request.app.state.gateway
    return UsageOut(
        daily_token_budget=request.app.state.settings.gateway_daily_token_budget,
        tokens_today=sum(d.input_tokens + d.output_tokens for d in days_out if d.day == today),
        days=days_out,
        by_model=await grouped(LlmUsage.model),
        by_purpose=await grouped(LlmUsage.purpose),
        models=gateway.models,
    )


def register_gateway_errors(app: FastAPI) -> None:
    """Limits answer 429 with Retry-After; a model outage on a non-streamed call answers 503."""

    @app.exception_handler(GatewayLimitError)
    async def limited(request: Request, exc: GatewayLimitError) -> JSONResponse:
        return problem(request, 429, str(exc), headers={"Retry-After": str(exc.retry_after)})

    @app.exception_handler(ModelError)
    async def model_failed(request: Request, exc: ModelError) -> JSONResponse:
        log.warning("gateway.request_failed", error=str(exc))
        detail = (
            "The AI model is busy or unavailable. Try again in a moment."
            if exc.retryable
            else "AI features are not configured on this server."
        )
        return problem(request, 503, detail, headers={"Retry-After": "10"})
