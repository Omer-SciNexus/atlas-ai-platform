"""Agent runs over HTTP.

Starting a run and deciding an action call the model (up to ``agent_max_steps`` turns) and
connectors. Those handlers use ``ShortTenantSessions``: the tenant is checked first, then each
piece of database work gets its own short transaction, so no pooled connection is held while
the model or a connector is working (see ``app.core.db``).
"""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import CurrentPrincipal, ShortTenantSessions, TenantSession, require
from app.core.rbac import Permission, has_permission
from app.core.security import Principal
from app.modules.agents import engine
from app.modules.agents.models import AgentAction, AgentRun
from app.modules.agents.tools import TOOLS, ToolContext
from app.modules.audit import service as audit
from app.modules.gateway.gateway import CallContext, Gateway
from app.modules.guardrails import injection
from app.modules.tenants.service import sync_current_user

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
    approver_note: str | None = Field(
        default=None,
        description="What the approver should know about this kind of action, for example "
        "that a Slack channel name is only a label.",
    )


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


def _action_out(action: AgentAction) -> ActionOut:
    out = ActionOut.model_validate(action)
    tool = TOOLS.get(action.tool)
    out.approver_note = tool.approver_note if tool is not None else None
    return out


async def _detail(session: AsyncSession, run_id: UUID) -> RunDetail:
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
        actions=[_action_out(a) for a in actions],
        transcript=engine.transcript(run.messages),
    )


def _visible(principal: Principal, run: AgentRun) -> bool:
    # Approvers see every run in the tenant; others see their own.
    return run.owner_sub == principal.subject or has_permission(
        principal.role, Permission.AGENTS_APPROVE
    )


async def _continue(ctx: ToolContext, run_id: UUID, state: engine.AgentState) -> None:
    """Continue a run as its owner, with the owner's stored role (never the role of the
    person whose decision resumed it). The model and tool calls are metered to the owner."""
    owner = await engine.owner_principal(ctx, run_id)
    if owner is None:
        return
    owner_ctx = ToolContext(
        owner, ctx.settings, ctx.sessionmaker, ctx.retriever, ctx.gateway, ctx.http
    )
    await engine.advance(owner_ctx, run_id, state)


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
    request: Request, principal: CurrentPrincipal, db: ShortTenantSessions, body: RunRequest
) -> RunDetail:
    """Give the agent a goal. It runs until it is done or an action needs approval."""
    gateway: Gateway = request.app.state.gateway
    await gateway.admit(CallContext(principal.tenant_id, principal.subject, "agent"))
    async with db.session() as session:
        # Records the caller's current role in ``users``: a run resumed after an approval
        # continues with the owner's role from there, not the approver's.
        tenant = (await sync_current_user(session, principal)).tenant
    ctx = _tool_ctx(request, principal)
    state = engine.initial_state(tenant.name, body.goal)
    run_id = await engine.create_run(ctx, body.goal, state)
    final_status = await engine.advance(ctx, run_id, state)
    async with db.session() as session:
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
    return [_action_out(a) for a in rows.all()]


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
    db: ShortTenantSessions,
    run_id: UUID,
    action_id: int,
    body: DecisionRequest,
) -> RunDetail:
    """Approve (the action is sent) or reject (the agent is told why) one waiting action.
    When it was the last one the run waited for, the run continues."""
    ctx = _tool_ctx(request, principal)
    settings = request.app.state.settings
    # A decision can let the run continue, which calls the model again: the rate limit and
    # the tenant's budget are checked first, before anything is decided, so a refusal
    # leaves the action waiting and the approver can try again.
    gateway: Gateway = request.app.state.gateway
    await gateway.admit(CallContext(principal.tenant_id, principal.subject, "agent"))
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
    async with db.session() as session:
        await audit.record(
            session,
            principal,
            "agent.action_approved" if body.approve else "agent.action_rejected",
            resource_type="agent_action",
            resource_id=str(action_id),
            details={"run_id": str(run_id), "note_chars": len(body.note or "")},
        )
    if resume is not None:
        await _continue(ctx, run_id, resume)
    async with db.session() as session:
        return await _detail(session, run_id)


@router.post(
    "/runs/{run_id}/resume",
    response_model=RunDetail,
    dependencies=[_APPROVE],
    responses={
        404: {"description": "The run does not exist."},
        409: {"description": "The run is not waiting, or still waits for a decision."},
    },
)
async def resume_run(
    request: Request, principal: CurrentPrincipal, db: ShortTenantSessions, run_id: UUID
) -> RunDetail:
    """Continue a run whose approved action never finished sending (the server stopped during
    the send). After ``agent_send_timeout_minutes`` such an action counts as finished:
    executed if the outbox shows it was sent, failed otherwise. Decisions do this too, so this
    is only needed when no decision is left to make."""
    ctx = _tool_ctx(request, principal)
    async with db.session() as session:
        if await session.get(AgentRun, run_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")
    # The run calls the model again: checked before the run is claimed, as for a decision.
    gateway: Gateway = request.app.state.gateway
    await gateway.admit(CallContext(principal.tenant_id, principal.subject, "agent"))
    state = await engine.claim_resume(ctx, run_id)
    if state is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The run is not waiting, or an action is still waiting for a decision or a send",
        )
    async with db.session() as session:
        await audit.record(
            session,
            principal,
            "agent.run_resumed",
            resource_type="agent_run",
            resource_id=str(run_id),
        )
    await _continue(ctx, run_id, state)
    async with db.session() as session:
        return await _detail(session, run_id)
