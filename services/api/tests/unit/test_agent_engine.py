"""The agent graph with a scripted model and fake tools: no database, no network.

Action records are captured in memory by replacing ``AgentEngine._record`` and
``_finish_action``; tool functions are replaced in ``TOOLS``.
"""

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.core.rbac import Role
from app.core.security import Principal
from app.modules.agents import engine as engine_module
from app.modules.agents.engine import STOPPED_ANSWER, AgentEngine, initial_state
from app.modules.agents.tools import TOOLS, Tool, ToolContext, ToolInputError
from app.modules.gateway.chat import ChatRequest, ChatResult, ToolCall
from app.modules.gateway.gateway import CallContext
from tests.support import make_settings


@dataclass
class ScriptedGateway:
    replies: list[ChatResult]
    requests: list[tuple[CallContext, ChatRequest, bool]] = field(default_factory=list)

    async def complete(
        self, ctx: CallContext, request: ChatRequest, *, route: str = "default", cache: bool = True
    ) -> ChatResult:
        self.requests.append((ctx, request, cache))
        return self.replies.pop(0)


def calls(*items: tuple[str, str, dict[str, Any]]) -> ChatResult:
    return ChatResult(
        content="",
        model="m",
        input_tokens=1,
        output_tokens=1,
        tool_calls=tuple(ToolCall(i, n, a) for i, n, a in items),
    )


def final(text: str) -> ChatResult:
    return ChatResult(content=text, model="m", input_tokens=1, output_tokens=1)


@dataclass
class Records:
    actions: list[dict[str, Any]] = field(default_factory=list)
    tool_runs: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> Records:
    rec = Records()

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
        rec.actions.append(
            {
                "step": step,
                "tool": call.name,
                "id": call.id,
                "risk": risk,
                "status": status,
                "result": result,
                "dlp": dlp or {},
            }
        )
        return len(rec.actions)

    async def finish(
        self: AgentEngine, action_id: int, status: str, result: dict[str, Any]
    ) -> None:
        rec.actions[action_id - 1].update(status=status, result=result)

    monkeypatch.setattr(AgentEngine, "_record", record)
    monkeypatch.setattr(AgentEngine, "_finish_action", finish)

    def fake(name: str) -> Tool:
        original = TOOLS[name]

        async def run(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            rec.tool_runs.append((name, args))
            if args.get("bad"):
                raise ToolInputError("'query' must be a non-empty string")
            return {"ok": name}

        return Tool(original.spec, original.risk, run, original.outbound_fields)

    for name in list(TOOLS):
        monkeypatch.setitem(TOOLS, name, fake(name))
    return rec


def make_engine(gateway: ScriptedGateway, max_steps: int = 5) -> AgentEngine:
    principal = Principal("dave", uuid.uuid4(), Role.EDITOR)
    ctx = ToolContext(
        principal,
        make_settings(),
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        gateway,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
    )
    return AgentEngine(ctx, uuid.uuid4(), max_steps=max_steps)


def tool_messages(state: Any) -> dict[str, dict[str, Any]]:
    return {
        m["tool_call_id"]: json.loads(m["content"])
        for m in state["messages"]
        if m["role"] == "tool"
    }


async def test_read_tool_runs_and_the_loop_continues(records: Records) -> None:
    gateway = ScriptedGateway(
        [calls(("c1", "search_documents", {"query": "aml policy"})), final("Here it is.")]
    )
    state = await make_engine(gateway).run(initial_state("Acme", "Find the AML policy"))
    assert state["final"] == "Here it is."
    assert state["awaiting"] == []
    assert state["steps"] == 2
    assert records.tool_runs == [("search_documents", {"query": "aml policy"})]
    assert records.actions[0]["status"] == "executed"
    assert tool_messages(state) == {"c1": {"ok": "search_documents"}}
    # The model sees the tools, and agent steps are never cached.
    ctx, request, cache = gateway.requests[0]
    assert ctx.purpose == "agent"
    assert cache is False
    assert {t.name for t in request.tools} == set(TOOLS)
    assert "Acme" in request.messages[0].content


async def test_write_tool_waits_for_approval(records: Records) -> None:
    gateway = ScriptedGateway(
        [
            calls(
                ("r1", "search_documents", {"query": "q"}),
                ("w1", "send_slack_message", {"channel": "ops", "text": "Mail a@b.io"}),
            )
        ]
    )
    state = await make_engine(gateway).run(initial_state("Acme", "Tell ops"))
    assert state["awaiting"] == ["w1"]
    assert state["final"] is None
    assert len(gateway.replies) == 0
    assert len(gateway.requests) == 1
    write = records.actions[1]
    assert write["status"] == "pending_approval"
    assert write["dlp"] == {"email": 1}  # a warning, not a block
    assert (
        "send_slack_message",
        {"channel": "ops", "text": "Mail a@b.io"},
    ) not in records.tool_runs
    assert set(tool_messages(state)) == {"r1"}  # the write has no result yet


async def test_card_number_blocks_the_write_and_the_agent_is_told(records: Records) -> None:
    gateway = ScriptedGateway(
        [
            calls(("w1", "create_crm_note", {"company": "X", "note": "Card 4111 1111 1111 1111"})),
            final("I could not add the note."),
        ]
    )
    state = await make_engine(gateway).run(initial_state("Acme", "Note the card"))
    assert state["awaiting"] == []
    assert state["final"] == "I could not add the note."
    assert records.actions[0]["status"] == "blocked"
    assert records.actions[0]["dlp"] == {"credit_card": 1}
    assert "card number" in tool_messages(state)["w1"]["error"]
    assert records.tool_runs == []


async def test_unknown_tool_is_reported_to_the_model(records: Records) -> None:
    gateway = ScriptedGateway([calls(("x1", "delete_everything", {})), final("ok")])
    state = await make_engine(gateway).run(initial_state("Acme", "goal"))
    assert "no tool named delete_everything" in tool_messages(state)["x1"]["error"]
    assert records.actions[0]["status"] == "failed"


async def test_bad_arguments_fail_the_action_but_not_the_run(records: Records) -> None:
    gateway = ScriptedGateway([calls(("c1", "search_documents", {"bad": True})), final("ok")])
    state = await make_engine(gateway).run(initial_state("Acme", "goal"))
    assert records.actions[0]["status"] == "failed"
    assert "non-empty" in tool_messages(state)["c1"]["error"]
    assert state["final"] == "ok"


async def test_step_limit_stops_and_answers_every_open_call(records: Records) -> None:
    gateway = ScriptedGateway(
        [
            calls(("c1", "search_documents", {"query": "a"})),
            calls(
                ("c2", "search_documents", {"query": "b"}),
                ("c3", "query_analytics", {"question": "c"}),
            ),
        ]
    )
    state = await make_engine(gateway, max_steps=2).run(initial_state("Acme", "goal"))
    assert state["final"] == STOPPED_ANSWER
    assert state["steps"] == 2
    replies = tool_messages(state)
    assert set(replies) == {"c1", "c2", "c3"}
    assert replies["c2"]["error"].startswith("not run")
    assert [r[0] for r in records.tool_runs] == ["search_documents"]


async def test_empty_final_reply_becomes_done(records: Records) -> None:
    state = await make_engine(ScriptedGateway([final("   ")])).run(initial_state("Acme", "goal"))
    assert state["final"] == "Done."


def test_transcript_drops_the_system_prompt() -> None:
    state = initial_state("Acme", "goal")
    assert [m["role"] for m in engine_module.transcript(state["messages"])] == ["user"]
