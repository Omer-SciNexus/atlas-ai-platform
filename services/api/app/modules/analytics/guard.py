"""Checks a model-written SQL statement before it runs.

The statement is parsed (sqlglot, PostgreSQL dialect), never matched with regular
expressions. It must be exactly one read query over the analytics tables:

- one statement; a ``SELECT`` (with or without ``WITH``) or a ``UNION`` / ``INTERSECT`` /
  ``EXCEPT`` of selects;
- no data change, schema change, ``SELECT INTO``, locking clause or utility command
  anywhere in the tree, including in CTEs and subqueries;
- tables only from the allowlist (or the query's own CTEs), and only in the ``analytics``
  schema: no system catalogs, no ``information_schema``, no table functions;
- every function must be on an allowlist (aggregates, window functions, and the date, math
  and text functions a business question needs); anything that reads server state or files
  (``pg_*``, ``current_setting``, ``set_config``, ``dblink``, ``lo_*``, ``version``) is
  refused by name as well, and schema-qualified function calls are refused;
- casts only to ordinary data types: no ``regclass``, ``oid`` and similar casts, which look
  up catalog objects by name;
- a row limit is added or lowered.

Anything the parser cannot handle, or any unexpected error while checking, refuses the query:
the guard fails closed.

This is the first of four layers. The database role the query runs as can only read these
tables, the transaction is read-only with a short timeout, and row-level security still
filters every row to the caller's tenant (docs/adr/0015).
"""

import sqlglot
import structlog
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.modules.analytics.schema import ALLOWED_TABLES

log = structlog.get_logger(__name__)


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


def _classes(*names: str) -> tuple[type[exp.Func], ...]:
    # By name, so a class that a future sqlglot renames is simply not allowed (fails closed).
    return tuple(getattr(exp, n) for n in names if hasattr(exp, n))


# Functions sqlglot knows (it has a class for them) that a query may call. Everything else is
# refused, including functions that are harmless but not needed: an allowlist cannot miss a
# dangerous function the way a denylist can.
_ALLOWED_FUNCTIONS = _classes(
    # Operators that sqlglot models as functions.
    "And",
    "Or",
    "Xor",
    "Exists",
    "RegexpLike",
    "RegexpILike",
    "Array",
    # Conditionals and casts (the type a value is cast to is checked separately).
    "Case",
    "If",
    "Coalesce",
    "Nullif",
    "Greatest",
    "Least",
    "Cast",
    "TryCast",
    # Aggregates.
    "Count",
    "Sum",
    "Avg",
    "Min",
    "Max",
    "Stddev",
    "StddevPop",
    "StddevSamp",
    "Variance",
    "VariancePop",
    "Corr",
    "CovarPop",
    "CovarSamp",
    "ArrayAgg",
    "GroupConcat",  # string_agg
    "LogicalAnd",  # bool_and
    "LogicalOr",  # bool_or
    "PercentileCont",
    "PercentileDisc",
    "Mode",
    # Window functions.
    "RowNumber",
    "Rank",
    "DenseRank",
    "PercentRank",
    "CumeDist",
    "Ntile",
    "Lag",
    "Lead",
    "FirstValue",
    "LastValue",
    "NthValue",
    # Math.
    "Abs",
    "Round",
    "Floor",
    "Ceil",
    "Trunc",
    "Sign",
    "Sqrt",
    "Pow",
    "Ln",
    "Log",
    "Exp",
    "WidthBucket",
    # Text.
    "Lower",
    "Upper",
    "Initcap",
    "Length",
    "Concat",
    "ConcatWs",
    "Substring",
    "Trim",
    "Replace",
    "RegexpReplace",
    "StrPosition",  # position
    "Left",
    "Right",
    "Pad",  # lpad, rpad
    "SplitPart",
    "Format",
    # Dates and times.
    "Extract",  # extract, date_part
    "TimestampTrunc",  # date_trunc
    "DateTrunc",
    "TimeToStr",  # to_char
    "StrToDate",  # to_date
    "StrToTime",
    "UnixToTime",  # to_timestamp
    "DateFromParts",  # make_date
    "TimestampFromParts",  # make_timestamp
    "MakeInterval",
    "JustifyDays",
    "JustifyHours",
    "JustifyInterval",
    "DateBin",
    "CurrentDate",
    "CurrentTimestamp",  # now()
    "CurrentTime",
    "Localtimestamp",
    "Localtime",
    "ToNumber",
    "GenerateSeries",
    "ExplodingGenerateSeries",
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
# Refused by name before the allowlist is checked, so the refusal is explicit and survives a
# mistake in the allowlist. sqlglot parses ``version()`` as a function it knows
# (CURRENT_VERSION), so both spellings are listed.
_DENIED_PREFIXES = ("pg_", "lo_", "dblink", "current_setting", "set_config", "query_to_", "xml")
_DENIED_NAMES = frozenset(
    {"inet_server_addr", "inet_client_addr", "version", "current_version", "txid_current"}
)

# Types a value may be cast to. Not on the list: regclass, regproc, oid and the other object
# identifier types (they look up catalog objects by name), and anything sqlglot does not know.
_T = exp.DataType.Type
_ALLOWED_TYPES = frozenset(
    {
        _T.SMALLINT,
        _T.INT,
        _T.BIGINT,
        _T.DECIMAL,
        _T.FLOAT,
        _T.DOUBLE,
        _T.MONEY,
        _T.TEXT,
        _T.VARCHAR,
        _T.CHAR,
        _T.BPCHAR,
        _T.BOOLEAN,
        _T.DATE,
        _T.TIME,
        _T.TIMETZ,
        _T.TIMESTAMP,
        _T.TIMESTAMPTZ,
        _T.INTERVAL,
    }
)


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous | exp.AnonymousAggFunc):
        return str(node.name).lower()
    return node.sql_name().lower()


def check_sql(sql: str, *, max_rows: int) -> str:
    """Return the statement to run (with a row limit), or raise ``UnsafeQueryError``."""
    try:
        return _check(sql, max_rows=max_rows)
    except UnsafeQueryError:
        raise
    except SqlglotError as exc:
        # ParseError, TokenError (for example an unterminated string) and the rest.
        raise UnsafeQueryError(f"The query could not be parsed: {str(exc)[:200]}") from None
    except Exception:
        # The guard fails closed: a query it could not check does not run.
        log.warning("analytics.guard_failed", exc_info=True)
        raise UnsafeQueryError("The query could not be checked. Write a simpler query.") from None


def _check(sql: str, *, max_rows: int) -> str:
    text = sql.strip().rstrip(";").strip()
    if not text:
        raise UnsafeQueryError("The query is empty.")
    statements = [s for s in sqlglot.parse(text, read="postgres") if s is not None]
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
        if isinstance(func.parent, exp.Dot):
            # pg_catalog.version(), other_schema.f(): a qualified name reaches any schema.
            raise UnsafeQueryError(f"Schema-qualified function {name} is not allowed.")
        if isinstance(func, exp.Anonymous | exp.AnonymousAggFunc):
            permitted = name in _ALLOWED_ANONYMOUS
        else:
            permitted = isinstance(func, _ALLOWED_FUNCTIONS)
        if not permitted:
            raise UnsafeQueryError(f"Function {name} is not allowed.")

    for data_type in tree.find_all(exp.DataType):
        if data_type.this not in _ALLOWED_TYPES:
            target = data_type.sql(dialect="postgres")
            raise UnsafeQueryError(f"Casting to {target} is not allowed.")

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


def _keeps_literal(literal: exp.Literal) -> bool:
    # Literals that only shape the result (row limits, sort and group positions, interval
    # lengths, rounding) are kept, so the stored text still reads as the query it was.
    parent = literal.parent
    if isinstance(parent, exp.Limit | exp.Offset | exp.Ordered | exp.Group | exp.Interval):
        return True
    return isinstance(parent, exp.Round) and literal.arg_key == "decimals"


def redact_sql(sql: str) -> str:
    """The query with its literal values replaced by ``?``, for the append-only audit log.

    A model-written query can carry personal data in its literals (a customer's name, an
    account number). The structure (tables, columns, functions, filters) stays readable.
    """
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
        for literal in list(tree.find_all(exp.Literal)):
            if not _keeps_literal(literal):
                # Printed as a bare ?, which reads as "a value was here".
                literal.replace(exp.Var(this="?"))
        return tree.sql(dialect="postgres")
    except Exception:
        # Never store text that could not be redacted.
        return "[query not stored: it could not be parsed]"
