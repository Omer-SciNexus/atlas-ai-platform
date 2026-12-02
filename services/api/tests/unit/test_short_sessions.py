"""Handlers that call a model hold no database connection while the model works.

Starting an agent run, deciding an action and answering an analytics question can take many
model turns. If they kept the request's transaction open meanwhile, a few dozen of them would
use up the connection pool, and the inner code (which opens sessions of its own) would wait
forever. These tests replace the model work with fakes that check no session is open, and use
a fake session factory that counts open sessions and keeps what each transaction committed.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.rbac import Role
from app.core.security import Principal
from app.main import create_app
from app.modules.agents import engine as engine_module
from app.modules.agents import router as agents_router
from app.modules.agents.models import AgentRun
from app.modules.agents.tools import ToolContext
from app.modules.analytics import service as analytics_service
from app.modules.gateway.gateway import CallContext
from tests.support import FakeIdP, make_settings
from tests.unit.fake_db import FakeDb

TENANT = uuid.uuid4()
RUN_ID = uuid.uuid4()


class StubGateway:
    models: dict[str, list[str]] = {}  # noqa: RUF012

    def __init__(self) -> None:
        self.admitted: list[CallContext] = []

    async def admit(self, ctx: CallContext) -> None:
        self.admitted.append(ctx)

    async def admit_search(self, ctx: CallContext) -> None:
        self.admitted.append(ctx)

    async def aclose(self) -> None:
        pass


def _run(status: str = "completed") -> AgentRun:
    now = datetime.now(UTC)
    return AgentRun(
        id=RUN_ID,
        tenant_id=TENANT,
        owner_sub="dave",
        goal="Share the ratio",
        status=status,
        messages=[],
        awaiting=[],
        steps=1,
        final_answer="Done.",
        error=None,
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
def db() -> FakeDb:
    return FakeDb(rows={AgentRun: _run()})


@pytest.fixture
def client(idp: FakeIdP, db: FakeDb) -> Iterator[TestClient]:
    settings = make_settings(redis_url="")
    app = create_app(settings)
    app.state.token_verifier = idp.verifier(settings)
    app.state.gateway = StubGateway()
    with TestClient(app) as c:
        app.state.sessionmaker = db
        yield c


def _auth(idp: FakeIdP, sub: str, role: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + idp.token(sub=sub, tenant_id=TENANT, roles=[role])}


# ---- Agents --------------------------------------------------------------------------------


def test_start_run_holds_no_connection_while_the_agent_runs(
    client: TestClient, idp: FakeIdP, db: FakeDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    class _Tenant:
        name = "Acme"

    class _Current:
        tenant = _Tenant()

    async def sync_current_user(session: Any, principal: Principal) -> _Current:
        # The owner's role is recorded inside a transaction of its own.
        seen["sync_open"] = db.open_sessions
        return _Current()

    async def create_run(ctx: ToolContext, goal: str, state: Any) -> uuid.UUID:
        return RUN_ID

    async def advance(ctx: ToolContext, run_id: uuid.UUID, state: Any) -> str:
        seen["advance_open"] = db.open_sessions
        return "completed"

    monkeypatch.setattr(agents_router, "sync_current_user", sync_current_user)
    monkeypatch.setattr(engine_module, "create_run", create_run)
    monkeypatch.setattr(engine_module, "advance", advance)

    resp = client.post(
        "/v1/agents/runs", json={"goal": "Share the ratio"}, headers=_auth(idp, "dave", "editor")
    )
    assert resp.status_code == 201, resp.text
    assert seen == {"sync_open": 1, "advance_open": 0}
    assert db.committed_actions() == ["agent.run_started"]


def test_resumed_run_continues_with_the_owners_role_not_the_approvers(
    client: TestClient, idp: FakeIdP, db: FakeDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def decide(ctx: ToolContext, *args: Any, **kwargs: Any) -> engine_module.AgentState:
        return engine_module.AgentState(messages=[], steps=1, awaiting=[], final=None)

    async def owner_principal(ctx: ToolContext, run_id: uuid.UUID) -> Principal:
        return Principal("dave", ctx.principal.tenant_id, Role.EDITOR)

    async def advance(ctx: ToolContext, run_id: uuid.UUID, state: Any) -> str:
        seen["principal"] = ctx.principal
        seen["open"] = db.open_sessions
        return "completed"

    monkeypatch.setattr(engine_module, "decide", decide)
    monkeypatch.setattr(engine_module, "owner_principal", owner_principal)
    monkeypatch.setattr(engine_module, "advance", advance)

    resp = client.post(
        f"/v1/agents/runs/{RUN_ID}/actions/7/decision",
        json={"approve": True},
        headers=_auth(idp, "alice", "owner"),
    )
    assert resp.status_code == 200, resp.text
    assert seen["open"] == 0
    assert seen["principal"].subject == "dave"
    assert seen["principal"].role == Role.EDITOR  # not alice's owner role
    assert db.committed_actions() == ["agent.action_approved"]


def test_resume_endpoint_refuses_a_run_with_nothing_to_resume(
    client: TestClient, idp: FakeIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def claim_resume(ctx: ToolContext, run_id: uuid.UUID) -> None:
        return None

    monkeypatch.setattr(engine_module, "claim_resume", claim_resume)
    resp = client.post(f"/v1/agents/runs/{RUN_ID}/resume", headers=_auth(idp, "alice", "admin"))
    assert resp.status_code == 409


def test_resume_endpoint_continues_a_settled_run(
    client: TestClient, idp: FakeIdP, db: FakeDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    advanced: list[Principal] = []

    async def claim_resume(ctx: ToolContext, run_id: uuid.UUID) -> engine_module.AgentState:
        return engine_module.AgentState(messages=[], steps=1, awaiting=[], final=None)

    async def owner_principal(ctx: ToolContext, run_id: uuid.UUID) -> Principal:
        return Principal("dave", ctx.principal.tenant_id, Role.VIEWER)

    async def advance(ctx: ToolContext, run_id: uuid.UUID, state: Any) -> str:
        advanced.append(ctx.principal)
        return "completed"

    monkeypatch.setattr(engine_module, "claim_resume", claim_resume)
    monkeypatch.setattr(engine_module, "owner_principal", owner_principal)
    monkeypatch.setattr(engine_module, "advance", advance)
    resp = client.post(f"/v1/agents/runs/{RUN_ID}/resume", headers=_auth(idp, "alice", "admin"))
    assert resp.status_code == 200, resp.text
    assert [p.role for p in advanced] == [Role.VIEWER]
    assert db.committed_actions() == ["agent.run_resumed"]


def test_editors_cannot_resume_runs(client: TestClient, idp: FakeIdP) -> None:
    resp = client.post(f"/v1/agents/runs/{RUN_ID}/resume", headers=_auth(idp, "dave", "editor"))
    assert resp.status_code == 403


@pytest.mark.parametrize(
    ("status", "detail"), [("suspended", "Tenant is suspended"), (None, "not provisioned")]
)
def test_inactive_tenant_cannot_start_runs(
    client: TestClient, idp: FakeIdP, db: FakeDb, status: str | None, detail: str
) -> None:
    db.tenant_status = status
    resp = client.post(
        "/v1/agents/runs", json={"goal": "Share the ratio"}, headers=_auth(idp, "dave", "editor")
    )
    assert resp.status_code == 403
    assert detail in resp.json()["detail"]


# ---- Analytics -----------------------------------------------------------------------------


def test_failed_analytics_question_is_audited_in_a_committed_transaction(
    client: TestClient, idp: FakeIdP, db: FakeDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []

    async def answer_question(*args: Any, **kwargs: Any) -> Any:
        seen.append(db.open_sessions)
        raise analytics_service.AnalyticsError("I could not write a working query.")

    monkeypatch.setattr(analytics_service, "answer_question", answer_question)
    resp = client.post(
        "/v1/analytics/query",
        json={"question": "Who are our customers?"},
        headers=_auth(idp, "bob", "viewer"),
    )
    assert resp.status_code == 422
    assert seen == [0]
    # Before, the event was written in the request's transaction, which the error rolled back.
    assert db.committed_actions() == ["analytics.failed"]
    assert db.rolled_back == []


def test_answered_analytics_question_stores_redacted_sql(
    client: TestClient, idp: FakeIdP, db: FakeDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = "SELECT name FROM customers WHERE name = 'Jane Roe' AND id = 4411 LIMIT 201"

    async def answer_question(*args: Any, **kwargs: Any) -> analytics_service.AnalyticsAnswer:
        assert db.open_sessions == 0
        return analytics_service.AnalyticsAnswer(
            question="Find Jane", sql=sql, explanation="x", columns=["name"], rows=[["Jane"]]
        )

    monkeypatch.setattr(analytics_service, "answer_question", answer_question)
    resp = client.post(
        "/v1/analytics/query", json={"question": "Find Jane"}, headers=_auth(idp, "bob", "viewer")
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["sql"] == sql  # the user still sees the query that ran
    (event,) = db.committed
    assert event.action == "analytics.queried"
    stored = event.details["sql"]
    assert stored == "SELECT name FROM customers WHERE name = ? AND id = ? LIMIT 201"
    assert "Jane" not in str(event.details)


def test_suspended_tenant_cannot_query_analytics(
    client: TestClient, idp: FakeIdP, db: FakeDb
) -> None:
    db.tenant_status = "suspended"
    resp = client.post(
        "/v1/analytics/query", json={"question": "How many?"}, headers=_auth(idp, "bob", "viewer")
    )
    assert resp.status_code == 403
    assert client.app.state.gateway.admitted == []  # type: ignore[attr-defined]
