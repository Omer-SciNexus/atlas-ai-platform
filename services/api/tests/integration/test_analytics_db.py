"""NL-to-SQL on real Postgres: the database layers hold even when the SQL guard is skipped.

``run_query`` is called directly with SQL the guard would refuse, to prove the role, the
read-only transaction, row-level security and the tenant check each stand on their own.
"""

import asyncio
from collections.abc import Callable
from typing import Any

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.db import create_sessionmaker, tenant_session
from app.modules.analytics.demo_data import Size, generate, load
from app.modules.analytics.guard import UnsafeQueryError
from app.modules.analytics.service import run_query
from tests.integration.environment import Env
from tests.integration.ids import TENANT_A, TENANT_B, TENANT_SUSPENDED, DbUrls
from tests.support import ScriptedChat, chat_reply

SIZE_A, SIZE_B = Size(customers=30, months=3), Size(customers=12, months=2)


@pytest.fixture(scope="module")
def analytics_data(db_urls: DbUrls) -> None:
    async def seed() -> None:
        conn = await asyncpg.connect(db_urls.owner_raw)
        try:
            await load(conn, TENANT_A, SIZE_A, 1)
            await load(conn, TENANT_B, SIZE_B, 2)
        finally:
            await conn.close()

    asyncio.run(seed())


def _run(
    db_urls: DbUrls, sql: str, tenant: Any = TENANT_A
) -> tuple[list[str], list[list[Any]], bool]:
    from sqlalchemy.ext.asyncio import create_async_engine

    async def go() -> tuple[list[str], list[list[Any]], bool]:
        engine = create_async_engine(db_urls.app)
        try:
            return await run_query(
                create_sessionmaker(engine), tenant, sql, max_rows=50, timeout_ms=3000
            )
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_each_tenant_sees_only_its_rows(db_urls: DbUrls, analytics_data: None) -> None:
    assert _run(db_urls, "SELECT count(*) FROM customers")[1] == [[SIZE_A.customers]]
    assert _run(db_urls, "SELECT count(*) FROM customers", TENANT_B)[1] == [[SIZE_B.customers]]
    expected = len(generate(TENANT_A, SIZE_A, 1)["transactions"])
    assert _run(db_urls, "SELECT count(*) FROM transactions")[1] == [[expected]]


def test_the_role_cannot_read_other_tables(db_urls: DbUrls, analytics_data: None) -> None:
    for sql in (
        "SELECT count(*) FROM public.documents",
        "SELECT * FROM public.audit_events",
        "SELECT * FROM public.tenants",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            _run(db_urls, sql)


def test_the_transaction_is_read_only(db_urls: DbUrls, analytics_data: None) -> None:
    with pytest.raises(DBAPIError, match="read-only transaction"):
        _run(db_urls, "DELETE FROM customers")
    with pytest.raises(DBAPIError):
        _run(db_urls, "SET TRANSACTION READ WRITE; DELETE FROM customers")
    assert _run(db_urls, "SELECT count(*) FROM customers")[1] == [[SIZE_A.customers]]


def test_changing_the_tenant_inside_the_query_is_caught(
    db_urls: DbUrls, analytics_data: None
) -> None:
    # Any role may set a custom setting, so the guard refuses set_config by name. If it ever
    # got through, the check after the query throws the rows away.
    with pytest.raises(UnsafeQueryError, match="access settings"):
        _run(db_urls, f"SELECT set_config('app.tenant_id', '{TENANT_B}', true)")


def test_the_api_role_cannot_read_analytics_directly(db_urls: DbUrls, analytics_data: None) -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    async def go() -> None:
        engine = create_async_engine(db_urls.app)
        try:
            async with tenant_session(create_sessionmaker(engine), TENANT_A) as session:
                await session.execute(text("SELECT count(*) FROM analytics.customers"))
        finally:
            await engine.dispose()

    # INHERIT FALSE: atlas_app may switch to the role, but has none of its rights itself.
    with pytest.raises(DBAPIError, match="permission denied"):
        asyncio.run(go())


def test_slow_queries_are_stopped(db_urls: DbUrls, analytics_data: None) -> None:
    with pytest.raises(DBAPIError, match="statement timeout"):
        _run(db_urls, "SELECT count(*) FROM transactions a, transactions b, transactions c")


def _query_reply(sql: str, chart: dict[str, str] | None = None) -> str:
    import json

    return json.dumps(
        {
            "sql": sql,
            "explanation": "Counts customers per segment.",
            "chart": chart or {"type": "none"},
        }
    )


def test_analytics_endpoint_end_to_end(make_env: Callable[..., Env], analytics_data: None) -> None:
    chat = ScriptedChat(
        [
            # A first query with a mistake; the database error goes back to the model once.
            chat_reply(_query_reply("SELECT segmnt, count(*) FROM customers GROUP BY 1")),
            chat_reply(
                _query_reply(
                    "SELECT segment, count(*) AS customers FROM customers "
                    "GROUP BY segment ORDER BY 2 DESC",
                    {"type": "bar", "x": "segment", "y": "customers"},
                )
            ),
        ]
    )
    env = make_env(chat=chat)
    resp = env.client.post(
        "/v1/analytics/query",
        json={"question": "Customers per segment?"},
        headers=env.auth(role="viewer"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["attempts"] == 2
    assert body["columns"] == ["segment", "customers"]
    assert sum(r[1] for r in body["rows"]) == SIZE_A.customers
    assert body["chart"] == {"type": "bar", "x": "segment", "y": "customers"}
    assert body["sql"].endswith("LIMIT 201")
    assert "segmnt" in chat.requests[1].messages[-1].content  # the error was fed back

    events = env.client.get("/v1/audit-events?limit=20", headers=env.auth(role="admin")).json()
    queried = next(e for e in events if e["action"] == "analytics.queried")
    assert queried["details"]["sql"] == body["sql"]


def test_analytics_endpoint_refuses_unsafe_sql(
    make_env: Callable[..., Env], analytics_data: None
) -> None:
    chat = ScriptedChat([chat_reply(_query_reply("DELETE FROM customers"))])
    env = make_env(chat=chat)
    resp = env.client.post(
        "/v1/analytics/query", json={"question": "Delete everyone"}, headers=env.auth()
    )
    assert resp.status_code == 422
    assert len(chat.requests) == 2  # one retry with the refusal reason
    assert "Only SELECT" in chat.requests[1].messages[-1].content


def test_analytics_endpoint_without_a_model_is_503(make_env: Callable[..., Env]) -> None:
    env = make_env()
    resp = env.client.post(
        "/v1/analytics/query", json={"question": "How many customers?"}, headers=env.auth()
    )
    assert resp.status_code == 503


def test_a_failed_question_is_audited(make_env: Callable[..., Env], analytics_data: None) -> None:
    # The audit event used to be written in the request's transaction, which the error
    # response rolled back. It now commits on its own.
    chat = ScriptedChat([chat_reply(_query_reply("DELETE FROM customers"))])
    env = make_env(chat=chat)
    resp = env.client.post(
        "/v1/analytics/query", json={"question": "Delete everyone"}, headers=env.auth()
    )
    assert resp.status_code == 422
    events = env.client.get("/v1/audit-events?limit=20", headers=env.auth(role="admin")).json()
    failed = [e for e in events if e["action"] == "analytics.failed"]
    assert failed
    assert failed[0]["details"] == {"question_chars": len("Delete everyone")}


def test_the_audit_log_keeps_the_query_without_its_values(
    make_env: Callable[..., Env], analytics_data: None
) -> None:
    sql = "SELECT count(*) AS customers FROM customers WHERE region = 'West' AND id > 3"
    env = make_env(chat=ScriptedChat([chat_reply(_query_reply(sql))]))
    resp = env.client.post(
        "/v1/analytics/query", json={"question": "Customers in the West?"}, headers=env.auth()
    )
    assert resp.status_code == 200, resp.text
    assert "'West'" in resp.json()["sql"]
    events = env.client.get("/v1/audit-events?limit=20", headers=env.auth(role="admin")).json()
    stored = next(e for e in events if e["action"] == "analytics.queried")["details"]["sql"]
    assert stored == (
        "SELECT COUNT(*) AS customers FROM customers WHERE region = ? AND id > ? LIMIT 201"
    )


def test_a_suspended_tenant_cannot_query(make_env: Callable[..., Env]) -> None:
    chat = ScriptedChat([chat_reply(_query_reply("SELECT 1"))])
    env = make_env(chat=chat)
    resp = env.client.post(
        "/v1/analytics/query",
        json={"question": "How many customers?"},
        headers=env.auth(tenant=TENANT_SUSPENDED),
    )
    assert resp.status_code == 403
    assert chat.requests == []
