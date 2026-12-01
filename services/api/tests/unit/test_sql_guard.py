"""The SQL guard: what model-written SQL may run, and the row limit it adds."""

import pytest

from app.modules.analytics.guard import UnsafeQueryError, check_sql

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
