# 0018. Hardening after a review: fenced jobs, short transactions, metered cancels, stricter guards

Status: accepted (2026-12-02). Amends [0005](0005-job-queue-in-postgres.md),
[0010](0010-hybrid-retrieval-and-reranking.md), [0012](0012-llm-gateway.md),
[0013](0013-agents-with-human-approval.md), [0014](0014-mcp-server.md),
[0015](0015-nl-to-sql-defense-in-depth.md) and [0016](0016-guardrails.md).

## Context

A review of the code against these records found places where the design held but the
details did not: states a crash could leave behind, connections held while a model works,
model calls that were not metered, and guards that a small change of input got past. None
broke tenant isolation. Each change below keeps the decision of the record it amends and
closes a gap in how it was built.

## Decision

**Ingestion queue (0005).**
- Every write to a job after it is claimed checks that the worker still owns it
  (`status = 'running'` and the same attempt number). A worker whose job was taken over
  finds that its write changed nothing, and stops without touching the document.
- A running job refreshes its lock while it works, so a slow job is no longer taken over
  only because it is slow. The lock timeout is now about dead workers, not slow jobs.
- Stale jobs are claimed before queued ones, through their own partial index.
- A job of a suspended tenant waits and is tried again later; the document is left as it is.
- Reading a PDF has a time limit. A file that takes longer fails with a message.

**Retrieval (0010).**
- The reranker gets 3 seconds instead of 15. If it is late, the fused order is used.
- Vector search only compares chunks embedded by the current model, so a model change does
  not mix vectors that cannot be compared. Old chunks are still found by keyword search
  until they are ingested again.
- `/v1/search` has its own per-user rate limit: each search costs an embedding.

**Gateway (0012).**
- Only errors that can pass (timeouts, 408, 409, 413, 429, 5xx) and a model that is gone
  (404, or a 400 that says the model is retired) count against the circuit breaker and move
  on to the fallback model. A request the provider refuses, such as one
  over the context limit, fails at once and does not turn the model off for other tenants.
- An answer the client stops while it streams is metered as `cancelled`, with tokens
  estimated from the text: the provider has spent them, so they count against the budget.
- The daily budget counter is seeded from `llm_usage` whenever it is missing, not only when
  it is checked, so a restart cannot reset it.
- Replies cut off at the length limit, or written by a fallback model, are not cached, and
  the cache key names the models of the route.

**Agents (0013).**
- An approved action whose send never finished (the process stopped) is settled after
  `ATLAS_AGENT_SEND_TIMEOUT_MINUTES`: executed if the outbox shows it went out, failed
  otherwise. `POST /v1/agents/runs/{id}/resume` then lets the run continue.
- Deciding an action and resuming a run check the rate limit and the tenant's budget first,
  because both let the run call the model again.
- A resumed run continues as its owner, with the owner's role, never the approver's. Every
  tool checks its permission.
- If a run fails part way, the steps it finished are kept.
- Data-loss prevention scans every text argument of an outgoing action, not only the
  message. Card numbers are found with any separators, IBANs in any case, and US routing
  numbers (ABA, with their checksum) block an action like the other bank data.

**MCP (0014).**
- Tools refuse suspended tenants, like the REST API.
- An identity provider outage answers 503, not 401, and tool errors show their reason.
- `ask_documents` runs the same injection checks and audit as `POST /v1/ask`.

**NL-to-SQL (0015).**
- Every function must be on an allowlist, not only the functions the parser does not know.
  Casts to types that reach server objects (`regclass`, `oid` and similar) are refused.
- Any error inside the guard refuses the query: the guard fails closed.
- The audit log stores the SQL with its literals replaced by `?`, so a name in a query does
  not end up in a log that cannot be edited.

**HTTP and guardrails (0016).**
- Request bodies over the limit are refused before they are read (1 MB, or the upload
  limit plus 1 MB for documents). Before, the whole body was read before the token was checked.
- The request id is always made by the server. A client's id is logged, not trusted.
- HTML hidden with `hidden` or `display:none` is not ingested. Bidirectional control
  characters and soft hyphens are removed like other invisible characters.
- Passage text is escaped inside the prompt, so a document cannot close its passage and
  open a fake one.

**Connections.** Handlers that call a model (ask, analytics, agent runs and decisions) no
longer hold one transaction for the whole request. They open short transactions before and
after the model call. The tenant's status is checked once per request, in its own short
transaction, before any of them. Postgres ends a transaction left idle for two minutes.

## Consequences

- A slow model or provider can no longer use up the connection pool: before, about twenty
  agent or analytics requests at once could make every other request wait.
- More, shorter transactions per request. A tenant suspended in the middle of a request is
  refused from its next request on, not part way through.
- Two migrations: 0009 (queue indexes) and 0010 (`cancelled` as a usage status).
- Cancelled answers are metered from an estimate, not the provider's count.
- Chunks ingested before this change may contain soft hyphens. They are now scored as
  suspicious at question time until the document is ingested again.
- The SQL function allowlist must grow when the analytics schema needs a new function.
