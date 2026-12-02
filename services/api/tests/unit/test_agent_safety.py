"""Agent safety without a database: data-loss prevention on every argument, permission checks
in the tools, a failed run keeping its progress, interrupted sends being settled, and resumed
runs keeping the owner's role.

The engine's own sessions use ``tests.unit.fake_db.FakeDb`` as the session factory.
"""

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Update

from app.core.rbac import Role
from app.core.security import Principal
from app.modules.agents import engine as engine_module
from app.modules.agents import tools as tools_module
from app.modules.agents.engine import (
    AgentEngine,
    advance,
    claim_resume,
    initial_state,
    is_stale_approval,
    owner_principal,
    scan_arguments,
)
from app.modules.agents.models import AgentAction, AgentRun, ConnectorOutbox
from app.modules.agents.tools import SLACK_CHANNEL_NOTE, TOOLS, ToolContext, ToolPermissionError
from app.modules.gateway.chat import ChatRequest, ChatResult, ModelError, ToolCall
from app.modules.gateway.gateway import CallContext
from tests.support import make_settings
from tests.unit.fake_db import FakeDb

TENANT = uuid.uuid4()
CARD = "4111 1111 1111 1111"


def _ctx(role: Role = Role.EDITOR, db: FakeDb | None = None, gateway: Any = None) -> ToolContext:
    return ToolContext(
        Principal("dave", TENANT, role),
        make_settings(),
        db,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        gateway,
        None,  # type: ignore[arg-type]
    )


# ---- Data-loss prevention ------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        {"channel": f"card-{CARD}", "text": "hello"},
        {"company": "Acme 4111.1111.1111.1111", "note": "ok"},
        {"channel": "ops", "text": "fine", "extra": {"nested": ["routing 021000021"]}},
        {"channel": "ops", "text": "acct gb82 west 1234 5698 7654 32"},
    ],
)
def test_every_argument_is_scanned(arguments: dict[str, Any]) -> None:
    kinds = {f.kind for f in scan_arguments(arguments)}
    assert kinds & {"credit_card", "us_routing", "iban"}


def test_clean_arguments_have_no_findings() -> None:
    assert scan_arguments({"channel": "risk-ops", "text": "The ratio was 13.1%."}) == []


@dataclass
class _Gateway:
    replies: list[ChatResult]
    requests: list[ChatRequest] = field(default_factory=list)

    async def complete(
        self, ctx: CallContext, request: ChatRequest, *, route: str = "default", cache: bool = True
    ) -> ChatResult:
        self.requests.append(request)
        if not self.replies:
            raise ModelError("the model is down", retryable=True)
        return self.replies.pop(0)


def _calls(*items: tuple[str, str, dict[str, Any]]) -> ChatResult:
    return ChatResult(
        content="",
        model="m",
        input_tokens=1,
        output_tokens=1,
        tool_calls=tuple(ToolCall(i, n, a) for i, n, a in items),
    )


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []

    async def record(
        self: AgentEngine,
        step: int,
        call: ToolCall,
        risk: str,
        status: str,
        result: dict[str, Any] | None,
        *,
        dlp: dict[str, int] | None = None,
    ) -> int:
        actions.append({"id": call.id, "status": status, "dlp": dlp or {}})
        return len(actions)

    async def finish(self: AgentEngine, action_id: int, status: str, result: Any) -> None:
        actions[action_id - 1]["status"] = status

    async def run(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(AgentEngine, "_record", record)
    monkeypatch.setattr(AgentEngine, "_finish_action", finish)
    for name, tool in list(TOOLS.items()):
        monkeypatch.setitem(
            TOOLS, name, tools_module.Tool(tool.spec, tool.risk, run, tool.approver_note)
        )
    return actions


async def test_a_card_number_in_the_channel_blocks_the_message(
    recorded: list[dict[str, Any]],
) -> None:
    gateway = _Gateway(
        [
            _calls(("w1", "send_slack_message", {"channel": CARD, "text": "Hi"})),
            ChatResult(content="Blocked.", model="m", input_tokens=1, output_tokens=1),
        ]
    )
    engine = AgentEngine(_ctx(gateway=gateway), uuid.uuid4(), max_steps=5)
    state = await engine.run(initial_state("Acme", "goal"))
    assert recorded[0]["status"] == "blocked"
    assert recorded[0]["dlp"] == {"credit_card": 1}
    assert state["awaiting"] == []


# ---- Tool permissions ----------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["send_slack_message", "create_crm_note"])
async def test_write_tools_need_the_approve_permission(tool: str) -> None:
    args = {"channel": "ops", "text": "hi", "company": "Acme", "note": "hi"}
    with pytest.raises(ToolPermissionError, match="agents:approve"):
        await tools_module.TOOLS[tool].run(_ctx(Role.EDITOR), args)


@pytest.mark.parametrize(
    ("tool", "permission"),
    [("search_documents", "documents:read"), ("query_analytics", "analytics:query")],
)
async def test_read_tools_check_their_permission(
    tool: str, permission: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools_module, "has_permission", lambda role, p: False)
    with pytest.raises(ToolPermissionError, match=permission):
        await tools_module.TOOLS[tool].run(_ctx(Role.OWNER), {"query": "q", "question": "q"})


def test_the_approver_is_told_the_channel_is_only_a_label() -> None:
    assert TOOLS["send_slack_message"].approver_note == SLACK_CHANNEL_NOTE
    assert "only a label" in SLACK_CHANNEL_NOTE


# ---- A failed run keeps its progress -------------------------------------------------------


async def test_advance_stores_progress_and_closes_open_calls(
    recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    saved: list[dict[str, Any]] = []

    class _Session:
        async def execute(self, statement: Any, *args: Any) -> None:
            table = getattr(statement, "table", None)
            if isinstance(statement, Update) and getattr(table, "name", "") == "agent_runs":
                saved.append(dict(statement.compile().params))

    class _Ctx:
        async def __aenter__(self) -> _Session:
            return _Session()

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(engine_module, "tenant_session", lambda *a, **k: _Ctx())

    async def failing(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("unexpected")

    tool = TOOLS["query_analytics"]
    monkeypatch.setitem(TOOLS, "query_analytics", tools_module.Tool(tool.spec, tool.risk, failing))
    gateway = _Gateway(
        [
            _calls(("c1", "search_documents", {"query": "a"})),
            _calls(
                ("c2", "search_documents", {"query": "b"}),
                ("c3", "query_analytics", {"question": "c"}),
            ),
        ]
    )
    status = await advance(_ctx(gateway=gateway), uuid.uuid4(), initial_state("Acme", "goal"))
    assert status == "failed"
    (values,) = saved
    assert values["status"] == "failed"
    assert values["steps"] == 2
    tool_replies = {
        m["tool_call_id"]: json.loads(m["content"])
        for m in values["messages"]
        if m["role"] == "tool"
    }
    # c1 and c2 ran before c3 failed; c3 gets an answer so the conversation stays valid.
    assert tool_replies["c1"] == {"ok": True}
    assert tool_replies["c2"] == {"ok": True}
    assert tool_replies["c3"]["error"].startswith("not run")
    # The action whose tool crashed is recorded as failed, not left as executed.
    assert [a["status"] for a in recorded] == ["executed", "executed", "failed"]


def test_close_open_calls_answers_only_unanswered_calls() -> None:
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "goal"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "a", "name": "search_documents", "arguments": {}},
                {"id": "b", "name": "search_documents", "arguments": {}},
            ],
        },
        {"role": "tool", "content": "{}", "tool_call_id": "a"},
    ]
    closed = engine_module._close_open_calls(messages)
    assert [m.get("tool_call_id") for m in closed[3:]] == ["b"]
    assert engine_module._close_open_calls(messages[:1]) == messages[:1]


# ---- Interrupted sends ---------------------------------------------------------------------


def _waiting_run() -> AgentRun:
    return AgentRun(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        owner_sub="dave",
        goal="g",
        status="awaiting_approval",
        messages=[{"role": "user", "content": "g"}],
        awaiting=["w1"],
        steps=1,
    )


def _approved(minutes_ago: int) -> AgentAction:
    return AgentAction(
        id=5,
        tenant_id=TENANT,
        tool="send_slack_message",
        tool_call_id="w1",
        risk="write",
        arguments={},
        status="approved",
        decided_by="alice",
        decided_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
    )


def test_an_approval_is_stale_only_after_the_send_timeout() -> None:
    cutoff = datetime.now(UTC) - timedelta(minutes=10)
    assert is_stale_approval(_approved(30), cutoff)
    assert not is_stale_approval(_approved(1), cutoff)
    rejected = _approved(30)
    rejected.status = "rejected"
    assert not is_stale_approval(rejected, cutoff)


async def test_a_send_that_never_finished_is_settled_as_failed_and_the_run_resumes() -> None:
    run, action = _waiting_run(), _approved(30)
    db = FakeDb(rows={AgentRun: run}, lists={"agent_actions": [action]})
    state = await claim_resume(_ctx(db=db), run.id)
    assert state is not None
    assert action.status == "failed"
    assert run.status == "running"
    reply = json.loads(state["messages"][-1]["content"])
    assert "did not finish" in reply["error"]


async def test_a_send_that_reached_the_outbox_is_settled_as_executed() -> None:
    run, action = _waiting_run(), _approved(30)
    outbox = ConnectorOutbox(id=9, connector="slack", payload={}, delivery="sandbox")
    db = FakeDb(rows={AgentRun: run}, lists={"agent_actions": [action]}, scalars=[outbox])
    state = await claim_resume(_ctx(db=db), run.id)
    assert state is not None
    assert action.status == "executed"
    assert action.result == {"delivered": True, "delivery": "sandbox", "outbox_id": 9}


async def test_a_send_still_in_progress_keeps_the_run_waiting() -> None:
    run, action = _waiting_run(), _approved(1)
    db = FakeDb(rows={AgentRun: run}, lists={"agent_actions": [action]})
    assert await claim_resume(_ctx(db=db), run.id) is None
    assert action.status == "approved"
    assert run.status == "awaiting_approval"


# ---- Resumed runs keep the owner's role ----------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "role"),
    [("editor", Role.EDITOR), ("owner", Role.OWNER), (None, Role.VIEWER), ("root", Role.VIEWER)],
)
async def test_owner_principal_uses_the_stored_role_or_the_least_privileged(
    stored: str | None, role: Role
) -> None:
    db = FakeDb(scalars=["dave", stored])
    # The approver is an owner; that must not matter.
    principal = await owner_principal(_ctx(Role.OWNER, db=db), uuid.uuid4())
    assert principal == Principal("dave", TENANT, role)


async def test_owner_principal_of_a_missing_run_is_none() -> None:
    assert await owner_principal(_ctx(db=FakeDb(scalars=[None])), uuid.uuid4()) is None
