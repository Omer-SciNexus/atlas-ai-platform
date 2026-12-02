"""Agent runs on real Postgres: reads run at once, writes wait for a second person, data-loss
prevention blocks card numbers, and every row stays in its tenant. The model is scripted."""

from collections.abc import Callable
from typing import Any

from app.modules.gateway.chat import ChatRequest, ChatResult
from tests.integration.environment import Env, _report, _unique
from tests.integration.ids import TENANT_A, TENANT_B, TENANT_SUSPENDED
from tests.support import ScriptedChat, chat_reply


def _headers(env: Env, sub: str, role: str, tenant: Any = TENANT_A) -> dict[str, str]:
    return {"Authorization": "Bearer " + env.idp.token(sub=sub, tenant_id=tenant, roles=[role])}


def _last_tool_result(request: ChatRequest) -> str:
    return next(m.content for m in reversed(request.messages) if m.role == "tool")


def test_write_waits_for_a_second_person_then_the_run_finishes(
    make_env: Callable[..., Env],
) -> None:
    token = _unique()

    def final(request: ChatRequest) -> ChatResult:
        assert '"approved": true' in _last_tool_result(request)
        return chat_reply(f"Posted the {token} summary to #risk-ops.")

    chat = ScriptedChat(
        [
            chat_reply("", ("search_documents", {"query": f"{token} ratio"})),
            chat_reply(
                "",
                (
                    "send_slack_message",
                    {"channel": "#risk-ops", "text": f"The {token} ratio was 13.1%."},
                ),
            ),
            final,
        ]
    )
    env = make_env(chat=chat)
    env.upload(_report(token))
    env.run_worker()
    dave = _headers(env, f"dave-{token}", "editor")

    started = env.client.post(
        "/v1/agents/runs", json={"goal": f"Share the {token} ratio"}, headers=dave
    )
    assert started.status_code == 201, started.text
    run = started.json()
    assert run["status"] == "awaiting_approval"
    search, slack = run["actions"]
    assert (search["tool"], search["status"], search["risk"]) == (
        "search_documents",
        "executed",
        "read",
    )
    assert token in search["result"]["passages"][0]["text"]
    assert (slack["status"], slack["risk"]) == ("pending_approval", "write")
    assert slack["arguments"]["channel"] == "#risk-ops"
    # The search result reached the model as a tool message.
    assert token in _last_tool_result(chat.requests[1])

    decision = f"/v1/agents/runs/{run['id']}/actions/{slack['id']}/decision"
    # An editor may run agents but not approve; the starter may not approve their own run.
    assert env.client.post(decision, json={"approve": True}, headers=dave).status_code == 403
    starter_admin = _headers(env, f"dave-{token}", "admin")
    assert (
        env.client.post(decision, json={"approve": True}, headers=starter_admin).status_code == 403
    )

    alice = _headers(env, f"alice-{token}", "admin")
    pending = env.client.get("/v1/agents/approvals", headers=alice).json()
    assert any(a["id"] == slack["id"] for a in pending)

    approved = env.client.post(decision, json={"approve": True, "note": "ok"}, headers=alice)
    assert approved.status_code == 200, approved.text
    done = approved.json()
    assert done["status"] == "completed"
    assert done["final_answer"] == f"Posted the {token} summary to #risk-ops."
    sent = next(a for a in done["actions"] if a["id"] == slack["id"])
    assert sent["status"] == "executed"
    assert sent["decided_by"] == f"alice-{token}"
    assert sent["result"]["delivery"] == "sandbox"
    outbox = env.sql(
        "SELECT connector, payload::text AS p FROM connector_outbox WHERE action_id = $1",
        slack["id"],
    )
    assert outbox[0]["connector"] == "slack"
    assert "13.1%" in outbox[0]["p"]

    assert env.client.post(decision, json={"approve": True}, headers=alice).status_code == 409
    # Another tenant cannot see the run at all.
    carol = _headers(env, "carol", "owner", TENANT_B)
    assert env.client.get(f"/v1/agents/runs/{run['id']}", headers=carol).status_code == 404
    events = env.client.get("/v1/audit-events?limit=50", headers=alice).json()
    actions = {e["action"] for e in events}
    assert {"agent.run_started", "agent.action_approved"} <= actions


def test_rejection_is_told_to_the_model(make_env: Callable[..., Env]) -> None:
    def after_rejection(request: ChatRequest) -> ChatResult:
        assert '"rejected": true' in _last_tool_result(request)
        assert "wrong channel" in _last_tool_result(request)
        return chat_reply("The reviewer rejected the message.")

    chat = ScriptedChat(
        [
            chat_reply(
                "", ("create_crm_note", {"company": "Harbor Logistics", "note": "Call back."})
            ),
            after_rejection,
        ]
    )
    env = make_env(chat=chat)
    run = env.client.post(
        "/v1/agents/runs", json={"goal": "Add a note"}, headers=_headers(env, "dave-r", "editor")
    ).json()
    action = run["actions"][0]
    resp = env.client.post(
        f"/v1/agents/runs/{run['id']}/actions/{action['id']}/decision",
        json={"approve": False, "note": "wrong channel"},
        headers=_headers(env, "alice-r", "admin"),
    ).json()
    assert resp["status"] == "completed"
    assert resp["actions"][0]["status"] == "rejected"
    assert env.sql("SELECT 1 FROM connector_outbox WHERE action_id = $1", action["id"]) == []


def test_card_numbers_are_blocked_before_approval(make_env: Callable[..., Env]) -> None:
    def after_block(request: ChatRequest) -> ChatResult:
        assert "data-loss prevention" in _last_tool_result(request)
        return chat_reply("I could not send it: it contained a card number.")

    chat = ScriptedChat(
        [
            chat_reply(
                "",
                (
                    "send_slack_message",
                    {"channel": "fraud", "text": "Card 4111 1111 1111 1111 was flagged."},
                ),
            ),
            after_block,
        ]
    )
    env = make_env(chat=chat)
    run = env.client.post(
        "/v1/agents/runs",
        json={"goal": "Report the card"},
        headers=_headers(env, "dave-b", "editor"),
    ).json()
    assert run["status"] == "completed"
    assert run["actions"][0]["status"] == "blocked"
    assert run["actions"][0]["dlp"] == {"credit_card": 1}


def test_viewers_cannot_run_agents(make_env: Callable[..., Env]) -> None:
    env = make_env(chat=ScriptedChat([chat_reply("hi")]))
    resp = env.client.post(
        "/v1/agents/runs", json={"goal": "do something"}, headers=_headers(env, "bob", "viewer")
    )
    assert resp.status_code == 403


def test_a_suspended_tenant_cannot_run_agents(make_env: Callable[..., Env]) -> None:
    chat = ScriptedChat([chat_reply("hi")])
    env = make_env(chat=chat)
    resp = env.client.post(
        "/v1/agents/runs",
        json={"goal": "do something"},
        headers=_headers(env, "dave-s", "editor", TENANT_SUSPENDED),
    )
    assert resp.status_code == 403
    assert chat.requests == []


def test_a_run_whose_send_was_interrupted_can_be_resumed(make_env: Callable[..., Env]) -> None:
    def after_resume(request: ChatRequest) -> ChatResult:
        assert "did not finish" in _last_tool_result(request)
        return chat_reply("The message may not have been sent.")

    chat = ScriptedChat(
        [
            chat_reply("", ("send_slack_message", {"channel": "ops", "text": "Weekly update."})),
            after_resume,
        ]
    )
    env = make_env(chat=chat)
    run = env.client.post(
        "/v1/agents/runs", json={"goal": "Tell ops"}, headers=_headers(env, "dave-i", "editor")
    ).json()
    action = run["actions"][0]
    assert action["status"] == "pending_approval"
    assert "only a label" in action["approver_note"]
    alice = _headers(env, "alice-i", "admin")
    resume = f"/v1/agents/runs/{run['id']}/resume"
    # Nothing to resume while the action waits for a decision.
    assert env.client.post(resume, headers=alice).status_code == 409

    # The process stopped after the approval was committed and before the send finished.
    env.sql(
        "UPDATE agent_actions SET status = 'approved', decided_by = 'alice-i', "
        "decided_at = now() - interval '1 hour' WHERE id = $1",
        action["id"],
    )
    resumed = env.client.post(resume, headers=alice)
    assert resumed.status_code == 200, resumed.text
    done = resumed.json()
    assert done["status"] == "completed"
    assert done["actions"][0]["status"] == "failed"
    assert done["final_answer"] == "The message may not have been sent."
    events = env.client.get("/v1/audit-events?limit=50", headers=alice).json()
    assert "agent.run_resumed" in {e["action"] for e in events}
    # The run continued as its owner, whose role was recorded when the run started.
    assert env.sql("SELECT role FROM users WHERE oidc_sub = 'dave-i'")[0]["role"] == "editor"
