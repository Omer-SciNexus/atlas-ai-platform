![Atlas](docs/assets/readme/atlas-hero-banner.png)

# Atlas

A multi-tenant enterprise AI knowledge and agent platform.

**Status:** phases 0 to 6 are built and tested: cited answers over hybrid search, an
evaluation suite, an LLM gateway, agents whose actions wait for a person's approval, an MCP
server, questions about data answered with checked SQL, and guardrails. The free deploy
(phase 7) is prepared but not live.

## What works today

- **Tenant isolation in the database.** Postgres row-level security filters every query to
  the caller's tenant, including vector search. Application code has no tenant filters to
  forget.
- **Document ingestion.** Upload `.txt`, `.md`, `.html` or `.pdf`. A separate worker parses
  the file, splits it into overlapping chunks at sentence and heading boundaries, embeds
  them, and stores them in pgvector. Failures are retried; the status is visible per document.
- **Answers with citations.** `/v1/ask` retrieves the most relevant passages and has the
  model answer only from them. Each statement comes back with the exact quote that supports
  it and its position in the source document; a quote the model invents is found and
  dropped. Answers stream as server-sent events. The default model runs on Groq's free tier;
  Claude is a setting away.
- **Hybrid retrieval.** Vector search and Postgres full-text search, fused by rank, with an
  optional cross-encoder reranker. Conversations are stored per person, and follow-ups are
  rewritten into standalone questions before search.
- **Measured quality.** An evaluation suite over a fictional bank's documents: retrieval
  (hit@k, MRR, nDCG), answers (correctness and faithfulness judged against references,
  declining when the documents do not say, resisting a planted prompt injection) and
  NL-to-SQL execution accuracy. Retrieval is a CI gate run with a keyless word-matching
  embedder: there, hybrid search ranks the right document first on 33 of 38 questions,
  against 27 for vector search alone and 31 for keyword search
  ([report](services/api/evals/reports/retrieval-ci.md)). That is a floor for CI, not a
  measure of semantic search.
- **LLM gateway.** Every model call goes through one place: fallback to the next model, a
  circuit breaker, per-user rate limits, per-tenant daily token budgets, a tenant-keyed
  cache, and metering of every call (usage page for admins).
- **Agents with human approval.** A LangGraph agent searches documents and queries data on
  its own, but a Slack message or CRM note waits until a second person with approval rights
  has seen the exact text. Card numbers and other sensitive data block the action.
- **Questions about data.** "Total card spending by category last month" becomes SQL written
  by the model and checked in four layers: a SQL parser with an allowlist, a database role
  that can only read the analytics tables, a read-only transaction with a timeout, and
  row-level security with a tamper check. The result comes with the query, a table and a chart.
- **MCP server.** Claude Desktop or any MCP client can search, ask and query with the
  user's own token and permissions.
- **Guardrails.** Prompt-injection signals at ingestion and question time, invisible
  characters removed, data-loss prevention on outbound actions, strict security headers and
  a nonce-based Content-Security-Policy in the web app.
- **Audit log.** Uploads, deletions, ingestion results, questions, SQL queries, agent runs
  and approvals are recorded in an append-only table.
- **Web app.** Single sign-on, a streaming answer view where each citation opens the source
  passage with the quote highlighted, conversation history, document upload with live
  ingestion status, passage search by mode, analytics with charts, agent runs with approval
  cards, model usage and the audit log for admins. Light and dark themes; works on a phone.

The design decisions are written down in [docs/adr](docs/adr/README.md).

## Architecture

```mermaid
flowchart LR
    user([Browser]) -->|sign in, PKCE| idp[Identity provider<br/>Keycloak locally]
    user -->|loads| web[Web app<br/>Next.js, runs in the browser]
    web -->|REST + SSE, bearer token from the IdP| api
    mcp([MCP client<br/>e.g. Claude Desktop]) -->|/mcp, user's token| api

    subgraph api[API: FastAPI modular monolith]
        direction TB
        rag[Ask and search<br/>hybrid retrieval, rerank, citations]
        agents[Agents<br/>LangGraph, approvals]
        sql[NL-to-SQL<br/>four-layer guard]
        guard[Guardrails<br/>injection, DLP]
        gw[LLM gateway<br/>fallback, breaker, budgets, cache]
        rag --> gw
        agents --> gw
        sql --> gw
    end

    api -->|tenant set per transaction| pg[(Postgres 16<br/>row-level security<br/>pgvector HNSW + full text<br/>job queue, audit log)]
    worker[Ingestion worker<br/>parse, chunk, embed] --> pg
    gw --> groq[Groq<br/>gpt-oss-120b, fallback 20b]
    gw -.->|optional| claude[Claude]
    rag --> voyage[Voyage<br/>voyage-4, rerank-2.5]
    worker --> voyage
    api -.->|optional| redis[(Redis<br/>rate limits, cache)]
    agents -->|after a second person approves| slack[Slack webhook, CRM]
```

Every tenant table has row-level security, so the API and the worker never filter by tenant
in application code. Every model call goes through the gateway, which meters it.

## Roadmap

| Phase | Scope | State |
|---|---|---|
| 0 | Tenancy foundation: OIDC auth, RBAC, Postgres row-level security, audit log | Done |
| 1 | Basic RAG with citations: ingestion, vector search, grounded answers | Done |
| 2 | Advanced RAG (hybrid search, reranking, conversations) and evals | Done |
| 3 | LLM gateway | Done |
| 4 | Agents and MCP with human approval | Done |
| 5 | NL-to-SQL | Done |
| 6 | Security hardening | Done |
| 7 | Deploy on free services (no card needed) | In progress: the API host is being chosen |

## Repository layout

```
services/api/     FastAPI service and ingestion worker (Python 3.13, uv): see services/api/README.md
services/api/evals/  Evaluation corpus, datasets, suites and reports: see its README
apps/web/         Web app (Next.js, TypeScript, Tailwind): see apps/web/README.md
infra/compose/    Local Postgres (pgvector), Redis and Keycloak
infra/neon/       Database role bootstrap for the free deploy
docs/adr/         Architecture decision records
docs/assets/      Images
```

## Quickstart

Requires Docker, [uv](https://docs.astral.sh/uv/) and pnpm.

```bash
pnpm dev:infra     # Postgres, Redis, Keycloak; waits until healthy
pnpm db:migrate    # apply migrations (owner role)
pnpm db:seed       # create the demo tenants
pnpm db:seed:analytics   # synthetic customers, accounts and transactions
pnpm demo:corpus   # the demo documents (a fictional bank's reports and policies)
pnpm api:dev       # API on http://localhost:8000 (OpenAPI docs at /docs)
pnpm worker:dev    # ingestion worker, in a second terminal
pnpm install       # web app dependencies (once)
pnpm web:dev       # web app on http://localhost:3000, in a third terminal
```

Open http://localhost:3000 and sign in as one of the demo users below.

No `.env` is needed to start. With no keys set:

- Search uses a simple word-matching embedder, good enough to try the flow.
- `/v1/ask` returns 503 until `ATLAS_GROQ_API_KEY` is set.

Both keys are free and need no card:

- [Groq](https://console.groq.com/keys) for answers: `ATLAS_GROQ_API_KEY`.
- [Voyage AI](https://dashboard.voyageai.com/) for real embeddings (200M free tokens):
  `ATLAS_EMBEDDING_PROVIDER=voyage` and `ATLAS_VOYAGE_API_KEY`.

Copy `.env.example` to `.env` and put the keys there. To use Claude instead (paid), set
`ATLAS_ANSWER_PROVIDER=anthropic` and `ATLAS_ANTHROPIC_API_KEY`.

The same flow from the command line: get a token for a demo user, upload a document and ask a question:

```bash
TOKEN=$(curl -s -X POST http://localhost:8080/realms/atlas/protocol/openid-connect/token \
  -d grant_type=password -d client_id=atlas-web -d username=alice -d password=alice \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["access_token"])')

curl -s http://localhost:8000/v1/me -H "Authorization: Bearer $TOKEN"

# Upload. The response has the document id and status "pending".
curl -s http://localhost:8000/v1/documents -H "Authorization: Bearer $TOKEN" -F file=@report.pdf

# List documents; wait until the status is "ready".
curl -s http://localhost:8000/v1/documents -H "Authorization: Bearer $TOKEN"

# The passages retrieval finds (no model call).
curl -s http://localhost:8000/v1/search -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"query": "net interest income"}'

# An answer with citations, streamed.
curl -N http://localhost:8000/v1/ask -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"question": "How did net interest income change?"}'
```

| User | Password | Tenant | Role |
|---|---|---|---|
| alice | alice | Acme Financial | admin |
| bob | bob | Acme Financial | viewer |
| dave | dave | Acme Financial | editor (runs agents; alice approves) |
| carol | carol | Globex Retail | owner |

Carol cannot see or search Alice's documents: they are in different tenants.

The Keycloak admin console is at http://localhost:8080 (admin / admin). All of these credentials
are local-only; the API refuses default credentials in staging and production.

Other commands: `pnpm api:test`, `pnpm api:lint`, `pnpm api:evals retrieval`, `pnpm web:test`,
`pnpm web:lint`, `pnpm dev:infra:down`.
