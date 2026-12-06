# 0015. Questions about data become SQL written by a model, checked in four layers

Status: accepted (2026-11-26), amended by [0018](0018-hardening-after-review.md).

## Context

Phase 5 answers questions such as "total card spending by category last month" from
customers, accounts and transactions. Letting a model write SQL is the flexible way to do
it, and the dangerous one: the SQL could change data, read other tables, read another
tenant's rows, or run forever.

## Decision

The data lives in an `analytics` schema with row-level security, like every tenant table.
The model gets the schema description (not `tenant_id`) and returns JSON with the SQL, a
plain explanation and a chart suggestion. The SQL then passes four independent layers:

1. **A parser, not a pattern.** sqlglot parses the SQL. It must be one `SELECT` (or a set
   operation of selects, with or without `WITH`); no data or schema change, `SELECT INTO`,
   locking clause or utility command anywhere in the tree; tables only from the allowlist
   or the query's own CTEs, only in `analytics`; unknown functions only from a short list,
   and `pg_*`, `set_config`, `current_setting`, `dblink`, `lo_*` refused by name in any
   spelling. A row limit is added or lowered.
2. **A role that can only read these tables.** The query runs after
   `SET LOCAL ROLE atlas_analytics`: a role that cannot log in and has `SELECT` on the three
   analytics tables and nothing else. The API's own role is a member `WITH INHERIT FALSE`:
   it may switch to the role, but gets none of its rights otherwise.
3. **A read-only transaction with a timeout** (`SET TRANSACTION READ ONLY`,
   `statement_timeout` 5 s, `search_path = analytics`).
4. **Row-level security, and a check that it was not tampered with.** RLS filters every row
   to the caller's tenant. Any role may change a custom setting such as `app.tenant_id`, so
   after the query the transaction checks that the tenant and role are unchanged; if not,
   the rows are thrown away and the event is logged as critical.

If the guard refuses the SQL or Postgres rejects it, the reason goes back to the model once.
The user sees the explanation, the checked SQL, the rows and a chart. Each query is audited
with its SQL.

## Consequences

- Integration tests run SQL that the guard would refuse straight against layers 2–4, to show
  each holds on its own (`tests/integration/test_analytics_db.py`).
- The model never sees the rows it produced (except as an agent tool result), so it cannot
  be steered by values in the data while writing the query.
- Allowlisted functions may need extending when a legitimate question needs one; the
  refusal message says which function was refused.
- The demo data is synthetic and deterministic (`app/modules/analytics/demo_data.py`), so the
  SQL evaluation has stable answers.
