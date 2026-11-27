from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.deps import CurrentPrincipal, TenantSession, require
from app.core.rbac import Permission, has_permission
from app.core.security import Principal
from app.modules.agents import engine
from app.modules.agents.models import AgentAction, AgentRun
from app.modules.agents.tools import TOOLS, ToolContext
from app.modules.audit import service as audit
from app.modules.gateway.gateway import CallContext, Gateway
from app.modules.guardrails import injection
from app.modules.tenants.models import Tenant

router = APIRouter(prefix="/v1/agents", tags=["agents"])

_RUN = Depends(require(Permission.AGENTS_RUN))
_APPROVE = Depends(require(Permission.AGENTS_APPROVE))


class RunRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=2000)


class DecisionRequest(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=500)


class ActionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: UUID
    step: int
    tool: str
    risk: str
    arguments: dict[str, Any]
    status: str
    result: dict[str, Any] | None
    dlp: dict[str, Any]
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str | None
    created_at: datetime


class RunSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    owner_sub: str
    goal: str
    status: str
    steps: int
    final_answer: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime


class RunDetail(RunSummary):
    actions: list[ActionOut]
    transcript: list[dict[str, Any]]


class ToolOut(BaseModel):
    name: str
    description: str
    risk: str


def _tool_ctx(request: Request, principal: Principal) -> ToolContext:
    state = request.app.state
    return ToolContext(
        principal, state.settings, state.sessionmaker, state.retriever, state.gateway, state.http
    )


async def _detail(session: TenantSession, run_id: UUID) -> RunDetail:
    run = await session.get(AgentRun, run_id, populate_existing=True)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")
    actions = (
        await session.scalars(
            select(AgentAction).where(AgentAction.run_id == run_id).order_by(AgentAction.id)
        )
    ).all()
    return RunDetail(
        **RunSummary.model_validate(run).model_dump(),
        actions=[ActionOut.model_validate(a) for a in actions],
        transcript=engine.transcript(run.messages),
    )


def _visible(principal: Principal, run: AgentRun) -> bool:
    # Approvers see every run in the tenant; others see their own.
    return run.owner_sub == principal.subject or has_permission(
        principal.role, Permission.AGENTS_APPROVE
    )


@router.get("/tools", response_model=list[ToolOut], dependencies=[_RUN])
async def list_tools() -> list[ToolOut]:
    """What an agent can do. ``write`` tools always wait for a person's approval."""
    return [
        ToolOut(name=t.spec.name, description=t.spec.description, risk=t.risk)
        for t in TOOLS.values()
    ]


@router.post(
    "/runs",
    response_model=RunDetail,
    status_code=status.HTTP_201_CREATED,
    dependencies=[_RUN],
    responses={429: {"description": "Rate limit or the tenant's daily AI budget reached."}},
)
async def start_run(
    request: Request, principal: CurrentPrincipal, session: TenantSession, body: RunRequest
) -> RunDetail:
    """Give the agent a goal. It runs until it is done or an action needs approval."""
    gateway: Gateway = request.app.state.gateway
    await gateway.admit(CallContext(principal.tenant_id, principal.subject, "agent"))
    tenant = (await session.scalars(select(Tenant))).one()
    ctx = _tool_ctx(request, principal)
    state = engine.initial_state(tenant.name, body.goal)
    run_id = await engine.create_run(ctx, body.goal, state)
    final_status = await engine.advance(ctx, run_id, state)
    await audit.record(
        session,
        principal,
        "agent.run_started",
        resource_type="agent_run",
        resource_id=str(run_id),
        details={
            "goal_chars": len(body.goal),
            "status": final_status,
            "goal_injection_score": injection.scan(body.goal).score,
        },
    )
    return await _detail(session, run_id)


@router.get("/runs", response_model=list[RunSummary], dependencies=[_RUN])
async def list_runs(
    principal: CurrentPrincipal,
    session: TenantSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> list[RunSummary]:
    stmt = select(AgentRun).order_by(AgentRun.created_at.desc()).limit(limit)
    if not has_permission(principal.role, Permission.AGENTS_APPROVE):
        stmt = stmt.where(AgentRun.owner_sub == principal.subject)
    return [RunSummary.model_validate(r) for r in (await session.scalars(stmt)).all()]


@router.get("/runs/{run_id}", response_model=RunDetail, dependencies=[_RUN])
async def get_run(principal: CurrentPrincipal, session: TenantSession, run_id: UUID) -> RunDetail:
    run = await session.get(AgentRun, run_id)
    if run is None or not _visible(principal, run):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")
    return await _detail(session, run_id)


@router.get("/approvals", response_model=list[ActionOut], dependencies=[_APPROVE])
async def pending_approvals(session: TenantSession) -> list[ActionOut]:
    """Actions in the tenant waiting for a decision, oldest first."""
    rows = await session.scalars(
        select(AgentAction)
        .where(AgentAction.status == "pending_approval")
        .order_by(AgentAction.created_at)
    )
    return [ActionOut.model_validate(a) for a in rows.all()]


@router.post(
    "/runs/{run_id}/actions/{action_id}/decision",
    response_model=RunDetail,
    dependencies=[_APPROVE],
    responses={
        403: {"description": "You started this run; someone else must decide."},
        409: {"description": "The action was already decided."},
    },
)
async def decide(
    request: Request,
    principal: CurrentPrincipal,
    session: TenantSession,
    run_id: UUID,
    action_id: int,
    body: DecisionRequest,
) -> RunDetail:
    """Approve (the action is sent) or reject (the agent is told why) one waiting action.
    When it was the last one the run waited for, the run continues."""
    ctx = _tool_ctx(request, principal)
    settings = request.app.state.settings
    try:
        resume = await engine.decide(
            ctx,
            run_id,
            action_id,
            approve=body.approve,
            note=body.note,
            require_second_person=settings.agent_require_second_person,
        )
    except engine.DecisionError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None
    await audit.record(
        session,
        principal,
        "agent.action_approved" if body.approve else "agent.action_rejected",
        resource_type="agent_action",
        resource_id=str(action_id),
        details={"run_id": str(run_id), "note_chars": len(body.note or "")},
    )
    if resume is not None:
        run = await session.get(AgentRun, run_id)
        owner = run.owner_sub if run else principal.subject
        # The run continues as its owner: the model and tool calls are metered to them.
        owner_ctx = ToolContext(
            Principal(owner, principal.tenant_id, principal.role),
            ctx.settings,
            ctx.sessionmaker,
            ctx.retriever,
            ctx.gateway,
            ctx.http,
        )
        await engine.advance(owner_ctx, run_id, resume)
    return await _detail(session, run_id)
