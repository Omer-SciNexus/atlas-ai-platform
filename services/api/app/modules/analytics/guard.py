"""Checks a model-written SQL statement before it runs.

The statement is parsed (sqlglot, PostgreSQL dialect), never matched with regular
expressions. It must be exactly one read query over the analytics tables:

- one statement; a ``SELECT`` (with or without ``WITH``) or a ``UNION`` / ``INTERSECT`` /
  ``EXCEPT`` of selects;
- no data change, schema change, ``SELECT INTO``, locking clause or utility command
  anywhere in the tree, including in CTEs and subqueries;
- tables only from the allowlist (or the query's own CTEs), and only in the ``analytics``
  schema: no system catalogs, no ``information_schema``, no table functions;
- functions sqlglot does not know are allowed only from a short list, and anything that
  reads server state or files (``pg_*``, ``current_setting``, ``set_config``, ``dblink``,
  ``lo_*``) is refused by name;
- a row limit is added or lowered.

This is the first of three layers. The database role the query runs as can only read these
tables, the transaction is read-only with a short timeout, and row-level security still
filters every row to the caller's tenant (docs/adr/0015).
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.modules.analytics.schema import ALLOWED_TABLES


class UnsafeQueryError(Exception):
    """The SQL was refused. The message says why, and is given back to the model."""


_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    getattr(exp, name)
    for name in (
        "Insert",
        "Update",
        "Delete",
        "Merge",
        "Create",
        "Drop",
        "Alter",
        "TruncateTable",
        "Command",
        "Copy",
        "Into",
        "Lock",
        "Grant",
        "Set",
        "Transaction",
        "Commit",
        "Rollback",
        "Use",
        "Pragma",
        "LoadData",
    )
    if hasattr(exp, name)
)

# Functions sqlglot parses as "Anonymous" (it has no class for them) that are fine to use.
_ALLOWED_ANONYMOUS = frozenset(
    {
        "date_part",
        "to_char",
        "to_date",
        "age",
        "justify_days",
        "make_date",
        "make_interval",
        "width_bucket",
        "percentile_cont",
        "percentile_disc",
        "mode",
        "initcap",
        "split_part",
        "btrim",
        "format",
        "date_bin",
        "div",
        "trunc",
        "sign",
        "bool_and",
        "bool_or",
        "array_agg",
        "string_agg",
        "rank",
        "dense_rank",
        "row_number",
        "ntile",
        "lag",
        "lead",
        "first_value",
        "last_value",
        "generate_series",
    }
)
_DENIED_PREFIXES = ("pg_", "lo_", "dblink", "current_setting", "set_config", "query_to_", "xml")
_DENIED_NAMES = frozenset({"inet_server_addr", "inet_client_addr", "version", "txid_current"})


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def check_sql(sql: str, *, max_rows: int) -> str:
    """Return the statement to run (with a row limit), or raise ``UnsafeQueryError``."""
    text = sql.strip().rstrip(";").strip()
    if not text:
        raise UnsafeQueryError("The query is empty.")
    try:
        statements = [s for s in sqlglot.parse(text, read="postgres") if s is not None]
    except ParseError as exc:
        raise UnsafeQueryError(f"The query could not be parsed: {str(exc)[:200]}") from None
    if len(statements) != 1:
        raise UnsafeQueryError("Write exactly one SQL statement.")
    tree = statements[0]

    if not isinstance(tree, exp.Select | exp.Union | exp.Intersect | exp.Except):
        raise UnsafeQueryError("Only SELECT queries are allowed.")

    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise UnsafeQueryError(f"{node.key.upper()} is not allowed; only read data.")
        if isinstance(node, exp.Lock):
            raise UnsafeQueryError("Locking clauses are not allowed.")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            # FROM some_function(...) or FROM (VALUES ...) used as a table.
            name = table.name or table.this.sql()
            if isinstance(table.this, exp.Anonymous) and name.lower() == "generate_series":
                continue
            raise UnsafeQueryError(f"Reading from {name} is not allowed.")
        name = table.name.lower()
        schema = (table.db or "").lower()
        if table.catalog:
            raise UnsafeQueryError("Database-qualified names are not allowed.")
        if schema and schema != "analytics":
            raise UnsafeQueryError(f"Schema {schema} is not allowed.")
        if name in cte_names and not schema:
            continue
        if name not in ALLOWED_TABLES:
            allowed = ", ".join(sorted(ALLOWED_TABLES))
            raise UnsafeQueryError(f"Table {name} does not exist. Use only: {allowed}.")

    for func in tree.find_all(exp.Func):
        name = _function_name(func)
        if name.startswith(_DENIED_PREFIXES) or name in _DENIED_NAMES:
            raise UnsafeQueryError(f"Function {name} is not allowed.")
        if isinstance(func, exp.Anonymous) and name not in _ALLOWED_ANONYMOUS:
            raise UnsafeQueryError(f"Function {name} is not allowed.")

    return _with_limit(tree, max_rows + 1).sql(dialect="postgres")


def _with_limit(tree: exp.Select | exp.SetOperation, limit: int) -> exp.Expression:
    """Add a LIMIT, or lower one that is too high. One more row than will be shown is
    fetched, so the caller can tell the user that the result was cut."""
    if isinstance(tree, exp.Select):
        current = tree.args.get("limit")
        if current is None:
            return tree.limit(limit)
        value = current.expression if isinstance(current, exp.Limit) else None
        if isinstance(value, exp.Literal) and value.is_int and int(value.this) <= limit:
            return tree
        return tree.limit(limit)
    # A set operation: wrap it so the limit applies to the whole result.
    return exp.select("*").from_(tree.subquery("q")).limit(limit)
