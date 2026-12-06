"""Questions about the numbers, answered with SQL the model writes and Atlas checks.

::

    question ─► model writes SQL (JSON: sql, explanation, chart) ─► guard (parse, allowlist,
    limit) ─► run as atlas_analytics, read-only, timeout, row-level security ─► rows

If the guard refuses the SQL or Postgres rejects it, the reason goes back to the model once
so it can fix its query. The model never sees the rows it produced; the user does. See
docs/adr/0015.
"""

import datetime as dt
import decimal
import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

import structlog
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import tenant_session
from app.modules.analytics.guard import UnsafeQueryError, check_sql, redact_sql
from app.modules.analytics.schema import schema_prompt
from app.modules.gateway.chat import ChatRequest, Message, ModelError
from app.modules.gateway.gateway import CallContext, Gateway

log = structlog.get_logger(__name__)

MAX_ATTEMPTS = 2

SYSTEM_PROMPT = """\
You write one PostgreSQL query that answers a question about a bank's data.

{schema}

Rules:
- Write a single read-only SELECT (WITH is fine). Use only the tables and columns above.
- Do not filter by tenant: access control is applied by the database.
- Money is in USD. Spending is negative amounts; use -amount or abs(amount) when the question \
is about how much was spent.
- "Last month", "this year" and similar are relative to the newest posted_at in the data: \
use (SELECT max(posted_at) FROM transactions) as "now".
- Give columns short readable names with AS. Round money to 2 decimals.
- Order the result in the way that answers the question. Return at most 50 rows unless the \
question asks for more.
- If the question cannot be answered from these tables, set "sql" to null and say why.

Reply with a JSON object only:
{{"sql": "...", "explanation": "one or two sentences, for a business user, on what the query \
does", "chart": {{"type": "bar" | "line" | "none", "x": "column name", "y": "column name"}}}}"""

# Not a question from the evaluation set (evals/datasets/sql.jsonl), so the evaluation does
# not measure how well the model copies its example. It shows the rules that are easy to get
# wrong: "now" from the data, spending as positive numbers, rounding, readable names.
EXAMPLES: list[tuple[str, str]] = [
    (
        "Which three merchants got the most card spending in the last 30 days?",
        '{"sql": "SELECT merchant, round(sum(-amount), 2) AS spent FROM transactions '
        "WHERE channel = 'card' AND amount < 0 AND merchant IS NOT NULL AND posted_at > "
        "(SELECT max(posted_at) FROM transactions) - interval '30 days' "
        'GROUP BY merchant ORDER BY spent DESC LIMIT 3", "explanation": "Adds up card '
        "payments per merchant over the 30 days before the newest transaction and keeps the "
        'top three.", "chart": {"type": "bar", "x": "merchant", "y": "spent"}}',
    ),
]


@dataclass(frozen=True, slots=True)
class Chart:
    type: Literal["bar", "line"]
    x: str
    y: str


@dataclass(slots=True)
class AnalyticsAnswer:
    question: str
    sql: str | None
    explanation: str
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    truncated: bool = False
    chart: Chart | None = None
    attempts: int = 0
    model: str | None = None


class AnalyticsError(Exception):
    """The question could not be turned into a safe, working query. Safe to show."""


def _json_value(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    return value


async def run_query(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    sql: str,
    *,
    max_rows: int,
    timeout_ms: int,
) -> tuple[list[str], list[list[Any]], bool]:
    """Run checked SQL as the analytics role. Returns columns, rows, and whether rows were cut."""
    async with tenant_session(sessionmaker, tenant_id) as session:
        # Order matters: the tenant is bound first (tenant_session), then the transaction is
        # made read-only and the role switched. A read-only transaction cannot be made
        # writable again, and the guard refuses SET, RESET and set_config.
        await session.execute(text("SET TRANSACTION READ ONLY"))
        await session.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
        await session.execute(text("SET LOCAL search_path = analytics"))
        await session.execute(text("SET LOCAL ROLE atlas_analytics"))
        result = await session.execute(text(sql))
        columns = list(result.keys())
        fetched = result.fetchmany(max_rows + 1)
        # Any role may change a custom setting such as app.tenant_id, so the guard is the
        # only thing that stops a query from calling set_config. Check it did not happen
        # anyway; if it did, the rows may belong to another tenant and are thrown away.
        bound = await session.scalar(
            text("SELECT current_setting('app.tenant_id', true) || '/' || current_user")
        )
        if bound != f"{tenant_id}/atlas_analytics":
            log.critical("analytics.tenant_binding_changed", sql=sql)
            raise UnsafeQueryError("The query changed its own access settings and was stopped.")
    rows = [[_json_value(v) for v in row] for row in fetched[:max_rows]]
    return columns, rows, len(fetched) > max_rows


def _db_error_message(exc: DBAPIError) -> str:
    # The first line of Postgres's message ("column x does not exist"), without driver noise.
    message = str(exc.orig).splitlines()[0] if exc.orig is not None else "query failed"
    for prefix in ("<class", "("):
        if message.startswith(prefix) and ">: " in message:
            message = message.split(">: ", 1)[1]
    return message[:300]


def _chart(raw: Any, columns: list[str]) -> Chart | None:
    if not isinstance(raw, dict) or raw.get("type") not in ("bar", "line"):
        return None
    x, y = raw.get("x"), raw.get("y")
    if x in columns and y in columns and x != y:
        return Chart(type=raw["type"], x=x, y=y)
    return None


async def answer_question(
    gateway: Gateway,
    ctx: CallContext,
    sessionmaker: async_sessionmaker[AsyncSession],
    question: str,
    *,
    max_rows: int,
    timeout_ms: int,
) -> AnalyticsAnswer:
    messages = [Message("system", SYSTEM_PROMPT.format(schema=schema_prompt()))]
    for example_question, example_reply in EXAMPLES:
        messages += [Message("user", example_question), Message("assistant", example_reply)]
    messages.append(Message("user", question))

    for attempt in range(1, MAX_ATTEMPTS + 1):
        result = await gateway.complete(
            ctx.for_purpose("sql"),
            ChatRequest(messages=messages, json_output=True, max_tokens=4_096),
        )
        try:
            reply = result.json()
            if not isinstance(reply, dict):
                raise ValueError("not an object")
        except ValueError:
            feedback = "Your reply was not a JSON object. Reply with the JSON object only."
            messages += [Message("assistant", result.content), Message("user", feedback)]
            continue

        explanation = str(reply.get("explanation") or "").strip()
        draft = reply.get("sql")
        if not draft:
            return AnalyticsAnswer(
                question=question,
                sql=None,
                explanation=explanation or "This question cannot be answered from the data.",
                attempts=attempt,
                model=result.model,
            )
        try:
            sql = check_sql(str(draft), max_rows=max_rows)
            columns, rows, truncated = await run_query(
                sessionmaker, ctx.tenant_id, sql, max_rows=max_rows, timeout_ms=timeout_ms
            )
        except UnsafeQueryError as exc:
            log.warning("analytics.refused", attempt=attempt, reason=str(exc))
            feedback = f"That query was refused: {exc} Write a corrected query."
        except DBAPIError as exc:
            message = _db_error_message(exc)
            log.warning("analytics.query_failed", attempt=attempt, error=message)
            if "statement timeout" in message:
                raise AnalyticsError("The query took too long. Try a narrower question.") from None
            feedback = f"PostgreSQL rejected that query: {message}. Write a corrected query."
        else:
            log.info("analytics.answered", attempt=attempt, rows=len(rows), truncated=truncated)
            return AnalyticsAnswer(
                question=question,
                sql=sql,
                explanation=explanation,
                columns=columns,
                rows=rows,
                truncated=truncated,
                chart=_chart(reply.get("chart"), columns),
                attempts=attempt,
                model=result.model,
            )
        messages += [Message("assistant", result.content), Message("user", feedback)]

    raise AnalyticsError("I could not write a working query for this question. Try rephrasing it.")


def audit_details(answer: AnalyticsAnswer, **extra: Any) -> dict[str, Any]:
    """What the audit log keeps about an answered question.

    The audit log is append-only, so the SQL is stored with its literal values replaced by
    ``?``: a filter on a customer's name or an account number must not stay there forever.
    The structure still shows what was read. The hash is of the stored text.
    """
    stored = redact_sql(answer.sql) if answer.sql else None
    return {
        **extra,
        "question_chars": len(answer.question),
        "sql": stored,
        "sql_sha256": hashlib.sha256(stored.encode()).hexdigest() if stored else None,
        "rows": len(answer.rows),
        "attempts": answer.attempts,
    }


__all__ = [
    "AnalyticsAnswer",
    "AnalyticsError",
    "ModelError",
    "answer_question",
    "audit_details",
    "run_query",
]
