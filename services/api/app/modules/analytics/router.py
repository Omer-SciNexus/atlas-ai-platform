from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core.deps import CurrentPrincipal, ShortTenantSessions, require
from app.core.rbac import Permission
from app.modules.analytics import service
from app.modules.analytics.schema import schema_payload
from app.modules.audit import service as audit
from app.modules.gateway.gateway import CallContext, Gateway

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])

_QUERY = Depends(require(Permission.ANALYTICS_QUERY))


class AnalyticsRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)


class ChartOut(BaseModel):
    type: str
    x: str
    y: str


class AnalyticsOut(BaseModel):
    question: str
    sql: str | None = Field(description="The query that ran, after Atlas's checks. Null if none.")
    explanation: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool = Field(description="More rows matched than are returned.")
    chart: ChartOut | None
    attempts: int
    model: str | None


@router.get("/schema", dependencies=[_QUERY])
async def schema() -> list[dict[str, Any]]:
    """The tables and columns questions can be about."""
    return schema_payload()


@router.post(
    "/query",
    response_model=AnalyticsOut,
    dependencies=[_QUERY],
    responses={
        422: {"description": "No safe, working query could be written for the question."},
        429: {"description": "Rate limit or the tenant's daily AI budget reached."},
        503: {"description": "The model is not configured or unavailable."},
    },
)
async def query(
    request: Request, principal: CurrentPrincipal, db: ShortTenantSessions, body: AnalyticsRequest
) -> AnalyticsOut:
    """Answer a question about customers, accounts and transactions with a checked SQL query."""
    gateway: Gateway = request.app.state.gateway
    settings = request.app.state.settings
    ctx = CallContext(principal.tenant_id, principal.subject, "sql")
    await gateway.admit(ctx)
    # No connection is held while the model writes SQL: the service opens its own short
    # transaction to run the query, and the audit event gets one of its own.
    try:
        answer = await service.answer_question(
            gateway,
            ctx,
            request.app.state.sessionmaker,
            body.question,
            max_rows=settings.analytics_max_rows,
            timeout_ms=settings.analytics_statement_timeout_ms,
        )
    except service.AnalyticsError as exc:
        # Committed on its own, before the error response: a failure is audited too.
        async with db.session() as session:
            await audit.record(
                session,
                principal,
                "analytics.failed",
                details={"question_chars": len(body.question)},
            )
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None

    async with db.session() as session:
        await audit.record(
            session, principal, "analytics.queried", details=service.audit_details(answer)
        )
    return AnalyticsOut(
        question=answer.question,
        sql=answer.sql,
        explanation=answer.explanation,
        columns=answer.columns,
        rows=answer.rows,
        row_count=len(answer.rows),
        truncated=answer.truncated,
        chart=ChartOut(type=answer.chart.type, x=answer.chart.x, y=answer.chart.y)
        if answer.chart
        else None,
        attempts=answer.attempts,
        model=answer.model,
    )
