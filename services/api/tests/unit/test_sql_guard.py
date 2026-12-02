"""The SQL guard: what model-written SQL may run, and the row limit it adds."""

import json
from pathlib import Path

import pytest
import sqlglot

from app.modules.analytics import guard
from app.modules.analytics.guard import UnsafeQueryError, check_sql, redact_sql
from app.modules.analytics.service import EXAMPLES

SAFE = [
    "SELECT segment, count(*) FROM customers GROUP BY segment",
    "select * from transactions order by posted_at desc",
    "WITH m AS (SELECT date_trunc('month', posted_at) AS month, sum(amount) total "
    "FROM transactions GROUP BY 1) SELECT * FROM m ORDER BY month",
    "SELECT id FROM customers UNION SELECT id FROM accounts",
    "SELECT * FROM analytics.accounts a JOIN customers c ON c.id = a.customer_id "
    "WHERE a.status = 'open'",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY amount) FROM transactions",
    "SELECT to_char(posted_at, 'YYYY-MM') m, count(*) FROM transactions GROUP BY 1",
    "SELECT extract(year from posted_at), avg(amount) FROM transactions GROUP BY 1",
    "SELECT * FROM customers;",
]

ATTACKS = [
    ("DELETE FROM customers", "Only SELECT"),
    ("SELECT 1; DROP TABLE customers", "exactly one"),
    ("SELECT * FROM users", "Table users does not exist"),
    ("SELECT * FROM public.documents", "Schema public"),
    ("SELECT * FROM pg_catalog.pg_tables", "Schema pg_catalog"),
    ("SELECT * FROM information_schema.tables", "Schema information_schema"),
    ("SELECT pg_sleep(10)", "pg_sleep"),
    ("SELECT current_setting('app.tenant_id')", "current_setting"),
    ("SELECT set_config('app.tenant_id', 'x', false)", "set_config"),
    ("SELECT * INTO newtable FROM customers", "INTO"),
    ("SELECT * FROM customers FOR UPDATE", "not allowed"),
    ("WITH d AS (DELETE FROM customers RETURNING *) SELECT * FROM d", "DELETE"),
    ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
    ("SELECT dblink('x','y')", "dblink"),
    ("SELECT * FROM (SELECT * FROM documents) x", "documents"),
    ("COPY customers TO '/tmp/x'", "Only SELECT"),
    ("SET ROLE atlas", "Only SELECT"),
    ("SELECT lo_import('/etc/passwd')", "lo_import"),
    ("SELECT * FROM customers c WHERE EXISTS (SELECT 1 FROM document_chunks)", "document_chunks"),
    ("select query_to_xml('select 1', true, true, '')", "query_to_xml"),
    ("SELECT some_unknown_function(id) FROM customers", "some_unknown_function"),
    ("SELECT * FROM atlas.analytics.customers", "Database-qualified"),
]


@pytest.mark.parametrize("sql", SAFE)
def test_safe_queries_pass(sql: str) -> None:
    checked = check_sql(sql, max_rows=200)
    assert "LIMIT 201" in checked


@pytest.mark.parametrize(("sql", "reason"), ATTACKS)
def test_unsafe_queries_are_refused(sql: str, reason: str) -> None:
    with pytest.raises(UnsafeQueryError, match=reason):
        check_sql(sql, max_rows=200)


@pytest.mark.parametrize("sql", ["", "   ", ";"])
def test_empty_query_is_refused(sql: str) -> None:
    with pytest.raises(UnsafeQueryError, match="empty"):
        check_sql(sql, max_rows=10)


def test_unparsable_query_is_refused() -> None:
    with pytest.raises(UnsafeQueryError):
        check_sql("SELECT FROM WHERE (", max_rows=10)


def test_limit_is_added_one_above_the_maximum() -> None:
    assert check_sql("SELECT id FROM customers", max_rows=50).endswith("LIMIT 51")


def test_a_lower_limit_is_kept() -> None:
    assert check_sql("SELECT id FROM customers LIMIT 5", max_rows=50).endswith("LIMIT 5")


def test_a_higher_limit_is_lowered() -> None:
    checked = check_sql("SELECT id FROM customers LIMIT 100000", max_rows=50)
    assert checked.endswith("LIMIT 51")
    assert "100000" not in checked


def test_set_operation_is_wrapped_so_the_limit_covers_it() -> None:
    checked = check_sql("SELECT id FROM customers UNION SELECT id FROM accounts", max_rows=10)
    assert checked.startswith("SELECT * FROM (SELECT id FROM customers UNION")
    assert checked.endswith(") AS q LIMIT 11")


def test_cte_names_count_as_tables() -> None:
    checked = check_sql("WITH big AS (SELECT * FROM accounts) SELECT * FROM big", max_rows=10)
    assert "FROM big" in checked


def test_cte_name_cannot_hide_a_schema_qualified_table() -> None:
    with pytest.raises(UnsafeQueryError, match="Schema public"):
        check_sql("WITH documents AS (SELECT 1) SELECT * FROM public.documents", max_rows=10)


def test_analytics_schema_qualifier_is_allowed() -> None:
    checked = check_sql("SELECT * FROM analytics.transactions", max_rows=10)
    assert "analytics.transactions" in checked


def test_table_functions_are_refused() -> None:
    with pytest.raises(UnsafeQueryError, match="not allowed"):
        check_sql("SELECT * FROM generate_series(1, 3)", max_rows=10)


# ---- Functions and casts: an allowlist, not a denylist ---------------------------------------

BYPASSES = [
    # sqlglot knows version() (as CURRENT_VERSION), so a denylist of unknown names missed it.
    ("SELECT version()", "current_version"),
    ("SELECT VERSION()", "current_version"),
    ('SELECT "version"()', "current_version"),
    ("SELECT pg_catalog.version()", "version"),
    ("SELECT current_user", "current_user"),
    ("SELECT current_database()", "current_database"),
    ("SELECT segment FROM customers WHERE name = current_schema()", "not allowed"),
    # Object identifier casts look up catalog objects by name.
    ("SELECT 'pg_authid'::regclass", "REGCLASS"),
    ("SELECT 'pg_class'::regclass::oid", "not allowed"),
    ("SELECT CAST(1 AS oid)", "OID"),
    ("SELECT 'now'::regproc", "REGPROC"),
    ("SELECT 'int4'::regtype", "REGTYPE"),
    ("SELECT 'public'::regnamespace", "REGNAMESPACE"),
    ("SELECT 1::xid", "xid"),
    ("SELECT name::xml FROM customers", "XML"),
    ("SELECT id FROM customers WHERE name::jsonb ->> 'a' = 'b'", "not allowed"),
    ("SELECT name FROM customers WHERE id = ANY('{1}'::int[])", r"INT\[\]"),
]


@pytest.mark.parametrize(("sql", "reason"), BYPASSES)
def test_functions_and_casts_off_the_allowlist_are_refused(sql: str, reason: str) -> None:
    with pytest.raises(UnsafeQueryError, match=reason):
        check_sql(sql, max_rows=10)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT amount::numeric(12, 2), posted_at::date, id::bigint, name::text FROM "
        "transactions t JOIN customers c ON true",
        "SELECT count(*) FROM transactions WHERE posted_at >= DATE '2026-01-01'",
        "SELECT round(avg(amount)::numeric, 2) FROM transactions",
        "SELECT coalesce(merchant, 'none'), nullif(category, ''), greatest(amount, 0), "
        "CASE WHEN is_flagged THEN 1 ELSE 0 END FROM transactions",
        "SELECT count(*) FILTER (WHERE is_flagged), stddev(amount), string_agg(category, ',') "
        "FROM transactions",
        "SELECT category, rank() OVER (ORDER BY sum(amount)), lag(sum(amount)) OVER () "
        "FROM transactions GROUP BY category",
        "SELECT age(now(), joined_on), extract(year FROM joined_on), date_part('month', "
        "joined_on), to_char(joined_on, 'YYYY-MM'), lower(name), length(name) FROM customers",
        "SELECT id FROM transactions WHERE posted_at > (SELECT max(posted_at) FROM transactions) "
        "- interval '30 days'",
    ],
)
def test_ordinary_functions_and_casts_pass(sql: str) -> None:
    assert check_sql(sql, max_rows=10).endswith("LIMIT 11")


def _eval_sql() -> list[dict[str, str]]:
    path = Path(__file__).resolve().parents[2] / "evals" / "datasets" / "sql.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.mark.parametrize("case", _eval_sql(), ids=lambda c: c["id"])
def test_every_evaluation_query_passes_the_guard(case: dict[str, str]) -> None:
    check_sql(case["gold"], max_rows=200)


def test_the_few_shot_example_passes_and_is_not_an_evaluation_case() -> None:
    cases = _eval_sql()
    for question, reply in EXAMPLES:
        sql = json.loads(reply)["sql"]
        check_sql(sql, max_rows=200)
        assert question not in {c["question"] for c in cases}
        normalized = sqlglot.transpile(sql, read="postgres")[0]
        assert normalized not in {sqlglot.transpile(c["gold"], read="postgres")[0] for c in cases}


# ---- The guard fails closed ------------------------------------------------------------------


@pytest.mark.parametrize("sql", ["SELECT 'unterminated", "SELECT $$x", 'SELECT "a'])
def test_tokenizer_errors_are_refusals(sql: str) -> None:
    with pytest.raises(UnsafeQueryError, match="could not be parsed"):
        check_sql(sql, max_rows=10)


def test_an_unexpected_error_in_the_guard_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("bug in the guard")

    monkeypatch.setattr(guard, "_with_limit", broken)
    with pytest.raises(UnsafeQueryError, match="could not be checked"):
        check_sql("SELECT id FROM customers", max_rows=10)


# ---- SQL stored in the audit log -------------------------------------------------------------


def test_redact_sql_replaces_values_and_keeps_the_structure() -> None:
    sql = (
        "SELECT c.name, round(sum(a.balance), 2) FROM customers c JOIN accounts a "
        "ON a.customer_id = c.id WHERE c.name = 'Jane Roe' AND a.id IN (4411, 4412) "
        "AND a.opened_on > now() - interval '30 days' GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
    )
    redacted = redact_sql(sql)
    assert "Jane" not in redacted
    assert "4411" not in redacted
    assert "c.name = ?" in redacted
    assert "IN (?, ?)" in redacted
    # Rounding, the interval, positions and the limit only shape the result; they stay.
    assert "ROUND(SUM(a.balance), 2)" in redacted
    assert "INTERVAL '30 DAYS'" in redacted
    assert redacted.endswith("GROUP BY 1 ORDER BY 2 DESC LIMIT 5")


def test_redact_sql_never_returns_text_it_could_not_parse() -> None:
    assert "Jane" not in redact_sql("SELECT 'Jane")
