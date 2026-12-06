# Atlas API

FastAPI service for Atlas. Python 3.13, managed with [uv](https://docs.astral.sh/uv/).
To run it locally with its dependencies, see the quickstart in the [root README](../../README.md).

## How a request is handled

```
RequestContextMiddleware   request id (made by the server, returned as X-Request-ID),
                           access log, problem+json 500s
BodySizeLimitMiddleware    413 for a body over the limit, before it is read
  → CurrentPrincipal       verify the OIDC access token locally against cached JWKS
  → require(permission)    RBAC: endpoints depend on permissions, never on role names
  → TenantSession          one transaction with SET LOCAL app.tenant_id; refuses
                           unprovisioned or suspended tenants. Handlers that call a
                           model open short transactions instead, so no connection
                           is held while the model works
  → Postgres RLS           every query is filtered to the caller's tenant
```

- **Tenant isolation is enforced by Postgres**, not by `WHERE` clauses in application code.
  Every tenant-scoped table has `FORCE ROW LEVEL SECURITY` and a `tenant_isolation` policy.
  The API connects as `atlas_app`, which neither owns the tables nor can bypass RLS.
  Migrations and seeding use the owner role `atlas`.
- **The tenant comes from the token** (`tenant_id` claim), and the role comes from the IdP's
  realm roles (`viewer` < `editor` < `admin` < `owner`). Users are created just-in-time on
  their first request to `/v1/me`.
- **The audit log is append-only**: the runtime role has no UPDATE, DELETE or TRUNCATE grant.
  Audit events are written in the same transaction as the change they describe.
- **Errors** are RFC 9457 `application/problem+json` and always include the request id.

## How a document becomes an answer

```
POST /v1/documents     store the file, create the document row and an ingestion job
                       (one transaction), return 201 with status "pending"
  -> worker            claim the job (FOR UPDATE SKIP LOCKED)
       parse           .txt / .md / .html / .pdf -> text blocks with heading and page
       chunk           about 1600 characters, cut at sentence ends, 200 overlap, new chunk per heading
       embed           title + heading + chunk -> 1024-dimension vector
       store           replace the document's chunks in pgvector, status "ready"

POST /v1/ask           a follow-up is first rewritten into a standalone question
  -> search            vector (cosine, HNSW) + keyword (Postgres full text), both under RLS
  -> fuse              reciprocal rank fusion, then an optional reranker (Voyage)
  -> guard             passages that look like prompt injection are marked or dropped
  -> gateway           rate limit and budget; the main model, or a fallback if it is down
  -> model             answers only from the numbered chunks and quotes the words it used
  -> check quotes      a quote counts as a citation only if it is found in its chunk
  -> response          answer segments, each with the quotes that support it; the turn is
                       stored in the user's conversation
```

- **The worker is a separate process** (`uv run python -m app.worker`), so parsing a large
  PDF never slows down a request. Jobs are retried with a growing delay; a job left by a dead
  worker is taken over after a timeout. A file that cannot be parsed fails at once with a
  message on the document.
- **Citations are checked by Atlas.** The model marks each quote with a `<cite>` tag; Atlas
  finds the exact quote in the source passage and drops any quote it cannot find, so each
  cited statement carries a real quote and its position in the document (docs/adr/0009).
  With Claude, the citations feature of the model API is used instead (docs/adr/0007).
- **No sources, no model call.** If retrieval finds nothing, the answer says so.
- **Every external part has an interface** with a keyless stand-in for tests: `Embedder`
  (Voyage / hash), `Reranker` (Voyage / none), `AnswerGenerator` (Groq or Claude /
  scripted), `ChatModel` (Groq / scripted), `BlobStore` (local disk / Postgres),
  `VectorStore` (pgvector).

## Beyond questions and answers

- **LLM gateway** (`modules/gateway`). Every model call goes through it: routing with
  fallback to the next model, a circuit breaker, a per-user rate limit and a per-tenant daily
  token budget (429 with `Retry-After`), a cache for deterministic calls keyed by tenant, and
  a row in `llm_usage` for every call. `GET /v1/usage` reports tokens per day, model and
  purpose. Redis is optional.
- **Conversations** (`modules/conversations`). Each question belongs to a conversation that
  only its author can read: the row-level security policy checks the user as well as the
  tenant. Follow-ups are rewritten into standalone questions before retrieval.
- **Analytics** (`modules/analytics`). Questions about customers, accounts and transactions
  become SQL written by the model. The SQL is parsed and checked against an allowlist, then
  runs as a role that can only read the analytics tables, in a read-only transaction with a
  timeout, under row-level security, and with a check that the tenant binding was not
  changed. Synthetic demo data: `scripts/seed_analytics.py`.
- **Agents** (`modules/agents`). A LangGraph loop with four tools. Search and analytics run at
  once; a Slack message or CRM note is stored as an action waiting for someone with
  `agents:approve` (not the person who started the run). Card numbers, social security numbers
  and IBANs in outbound text block the action. Paused runs live in Postgres under RLS.
- **MCP server** (`modules/mcp`). `/mcp` serves `list_documents`, `search_documents`,
  `ask_documents` and `query_analytics` to MCP clients, with the caller's bearer token,
  permissions and tenant. Read tools only.
- **Guardrails** (`modules/guardrails`). Prompt-injection signals at ingestion and at
  question time, personal-data detection for outbound actions, security headers on every
  response.
- **Evaluation** (`evals/`). Retrieval, answer and NL-to-SQL suites over a fictional bank's
  documents; the retrieval suite is a CI gate. See [evals/README.md](evals/README.md).

The reasons behind these choices are in [docs/adr](../../docs/adr/README.md).

## Layout

```
app/core/        config, db, auth (security, deps, rbac), errors, logging, middleware
app/modules/     feature modules:
  tenants/       users and tenants (/v1/me)
  audit/         append-only audit log
  documents/     upload, list, delete; blob storage; document, chunk and job tables
  ingestion/     parsers, chunker, the job pipeline
  retrieval/     vector and keyword search, rank fusion, reranker
  llm/           embedding and answer providers, citation checks
  rag/           search and ask endpoints
  conversations/ stored conversations, follow-up rewriting
  gateway/       routing, fallback, limits, cache, usage metering (/v1/usage)
  analytics/     NL-to-SQL: schema, SQL guard, demo data (/v1/analytics)
  agents/        LangGraph agent, tools, approvals (/v1/agents)
  mcp/           MCP server (/mcp)
  guardrails/    prompt-injection signals, personal-data detection
  health/        liveness and readiness
app/worker.py    ingestion worker entry point
evals/           evaluation corpus, datasets, suites and reports
migrations/      Alembic migrations (RLS policies and grants live here)
scripts/         db_roles.sql (database roles), seed.py (demo tenants),
                 seed_analytics.py (demo banking data), load_demo_corpus.py (demo documents)
tests/unit/      no external services
tests/integration/  real Postgres via testcontainers (skipped without Docker)
```

## Endpoints

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | `/healthz` | none | Liveness: the process is up |
| GET | `/readyz` | none | Readiness: database and Redis reachable |
| GET | `/v1/me` | authenticated | Current user, role, permissions and tenant |
| GET | `/v1/audit-events` | `audit:read` | Audit events for the caller's tenant, newest first (`before` pages back) |
| POST | `/v1/documents` | `documents:write` | Upload a file (multipart `file`, optional `title`); 200 if the same file exists |
| GET | `/v1/documents` | `documents:read` | List documents, newest first (`limit`, `cursor`) |
| GET | `/v1/documents/{id}` | `documents:read` | One document with its ingestion status |
| DELETE | `/v1/documents/{id}` | `documents:write` | Delete a document, its chunks and its file |
| POST | `/v1/search` | `documents:read` | The passages that best match a query (no model call); `mode`: `hybrid`, `vector` or `keyword` |
| POST | `/v1/ask` | `documents:read` | An answer with citations; server-sent events, or JSON with `"stream": false`; `conversation_id` for follow-ups |
| GET | `/v1/conversations` | `documents:read` | The caller's own conversations |
| GET, DELETE | `/v1/conversations/{id}` | `documents:read` | One conversation with its messages; delete it |
| GET | `/v1/usage` | `audit:read` | Model usage per day, model and purpose; the daily budget |
| GET | `/v1/analytics/schema` | `analytics:query` | Tables and columns questions can be about |
| POST | `/v1/analytics/query` | `analytics:query` | A question answered with checked SQL: rows, SQL, explanation, chart hint |
| GET | `/v1/agents/tools` | `agents:run` | The agent's tools and whether each needs approval |
| POST | `/v1/agents/runs` | `agents:run` | Start a run with a goal; returns when done or waiting for approval |
| GET | `/v1/agents/runs`, `/v1/agents/runs/{id}` | `agents:run` | Runs (approvers see all in the tenant) and one run with its actions and transcript |
| GET | `/v1/agents/approvals` | `agents:approve` | Actions waiting for a decision |
| POST | `/v1/agents/runs/{id}/actions/{action_id}/decision` | `agents:approve` | Approve (send) or reject an action; the run continues |
| POST | `/mcp` | bearer token | MCP server (streamable HTTP) |

`/v1/ask` events: `conversation` (its id and the question used for retrieval), `sources`
(retrieved passages), `delta` (answer text for a segment),
`citation` (a quote supporting a segment), `done` (model and token usage), and `error` if the
model fails after the stream has started.

## Development

```bash
uv sync                          # install dependencies
uv run pytest                    # all tests (integration tests need Docker)
# Or point the integration tests at a Postgres server that is already running (a fresh
# database is created and dropped per run):
ATLAS_TEST_POSTGRES_URL=postgresql://atlas:atlas@localhost:55432/atlas uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy app tests scripts evals   # strict mode
uv run python -m evals retrieval # evaluation suites (answers and sql need a Groq key)
uv run alembic revision -m "..." # new migration (write RLS policy + grants for new tables)
```

Every new tenant-scoped table needs, in its migration: a `tenant_id` column, `ENABLE` and
`FORCE ROW LEVEL SECURITY`, a `tenant_isolation` policy, and explicit grants for `atlas_app`.
Add a test in `tests/integration/test_rls.py` that proves another tenant cannot read or write it.

## Configuration

All settings are environment variables prefixed with `ATLAS_` (see `app/core/config.py` and
`.env.example` at the repository root). Every setting has a local default. Outside `local`/`test`,
the service refuses to start with default database credentials, non-JSON logs, symmetric JWT
algorithms, or the keyless hash embedder.

| Setting | Default | Meaning |
|---|---|---|
| `ATLAS_EMBEDDING_PROVIDER` | `hash` | `hash` (keyless, word matching, local only) or `voyage` |
| `ATLAS_EMBEDDING_MODEL` | `voyage-4` | Covered by Voyage's free 200M tokens |
| `ATLAS_VOYAGE_API_KEY` | none | Required for `voyage` |
| `ATLAS_ANSWER_PROVIDER` | `groq` | `groq` (free tier) or `anthropic` (Claude, paid) |
| `ATLAS_GROQ_API_KEY` | none | Without it (with `groq`), `/v1/ask` returns 503 |
| `ATLAS_GROQ_MODEL` | `openai/gpt-oss-120b` | Groq model that writes answers |
| `ATLAS_ANTHROPIC_API_KEY` | none | Used with `anthropic` |
| `ATLAS_CHAT_MODEL` | `claude-opus-5-5` | Claude model, with `anthropic` |
| `ATLAS_RETRIEVAL_TOP_K` | `8` | Passages given to the model |
| `ATLAS_RETRIEVAL_MODE` | `hybrid` | `hybrid` (vector + keyword) or `vector` |
| `ATLAS_RERANK_PROVIDER` | `none` | `voyage` reranks the candidates (needs the Voyage key) |
| `ATLAS_GROQ_FALLBACK_MODELS` | `["openai/gpt-oss-20b"]` | Tried in order when the main model fails |
| `ATLAS_GATEWAY_DAILY_TOKEN_BUDGET` | `2000000` | Tokens per tenant per UTC day; 0 = no limit |
| `ATLAS_GATEWAY_USER_REQUESTS_PER_MINUTE` | `20` | Model-backed requests per user |
| `ATLAS_REDIS_URL` | local Redis | Empty: limits and cache stay in the process |
| `ATLAS_INJECTION_ACTION` | `flag` | Suspicious passages: `flag` (warn the model) or `drop` |
| `ATLAS_AGENT_REQUIRE_SECOND_PERSON` | `true` | The run's starter may not approve its actions |
| `ATLAS_SLACK_WEBHOOK_URL` | none | Approved Slack messages are also sent here |
| `ATLAS_MCP_ENABLED` | `true` | Serve MCP at `/mcp` |
| `ATLAS_OIDC_ROLES_CLAIM` | `roles` | A flat roles claim, for IdPs other than Keycloak |
| `ATLAS_BLOB_STORE` | `local` | `postgres` keeps uploaded files in the database |
| `ATLAS_EMBEDDED_WORKER` | `false` | Run the ingestion worker inside the API process |
| `ATLAS_BLOB_DIR` | `data/blobs` | Uploaded files (`local` store); the API and the worker must share it |

Changing the embedding provider or model means ingesting every document again.

## Container image

```bash
docker build -t atlas-api services/api
docker run --env-file .env atlas-api alembic upgrade head   # migrations, as the owner role
docker run --env-file .env -p 8000:8000 -v atlas-blobs:/data/blobs atlas-api
docker run --env-file .env -v atlas-blobs:/data/blobs atlas-api python -m app.worker
```

The API and the worker are the same image with a different command. They share the blob
volume, or set `ATLAS_BLOB_STORE=postgres` and no volume is needed. For one-container hosting,
`ATLAS_EMBEDDED_WORKER=true` runs the worker inside the API process.
