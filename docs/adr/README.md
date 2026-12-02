# Architecture decision records

Each record states one decision: the situation, what was chosen, and what it costs.
A record is not edited after it is accepted; a later record replaces it.

| # | Decision | Status |
|---|---|---|
| [0001](0001-modular-monolith-and-worker.md) | One API service with feature modules, plus a separate ingestion worker | Accepted |
| [0002](0002-tenant-isolation-with-row-level-security.md) | Tenant isolation is enforced by Postgres row-level security | Accepted |
| [0003](0003-identity-from-the-idp-permissions-in-the-api.md) | Identity and roles come from the identity provider; the API checks permissions | Accepted |
| [0004](0004-vectors-in-postgres.md) | Vectors live in Postgres (pgvector) behind a `VectorStore` interface | Accepted |
| [0005](0005-job-queue-in-postgres.md) | The ingestion queue is a Postgres table | Amended by 0018 |
| [0006](0006-embedding-model-and-fixed-dimensions.md) | One embedding size (1024), Voyage in production, a keyless embedder for development | Accepted |
| [0007](0007-citations-from-the-model-api.md) | Citations come from the Claude citations feature, not from parsing the answer | Amended by 0009 |
| [0008](0008-web-app-signs-in-from-the-browser.md) | The web app signs in from the browser (PKCE) and calls the API directly | Accepted |
| [0009](0009-free-model-providers.md) | Free model providers by default (Groq, Voyage), with citations checked by Atlas | Accepted |
| [0010](0010-hybrid-retrieval-and-reranking.md) | Hybrid retrieval: vector and keyword search fused by rank, then an optional reranker | Amended by 0018 |
| [0011](0011-evaluation-suite.md) | An evaluation suite in the repository, with a retrieval gate in CI | Accepted |
| [0012](0012-llm-gateway.md) | All model calls go through one gateway in the API | Amended by 0018 |
| [0013](0013-agents-with-human-approval.md) | Agents: a LangGraph loop; read tools run, write tools wait for a second person | Amended by 0018 |
| [0014](0014-mcp-server.md) | Atlas is an MCP server, with the caller's identity and read tools only | Amended by 0018 |
| [0015](0015-nl-to-sql-defense-in-depth.md) | Questions about data become SQL written by a model, checked in four layers | Amended by 0018 |
| [0016](0016-guardrails.md) | Guardrails: injection signals, data-loss prevention on outbound actions, hardened HTTP | Amended by 0018 |
| [0017](0017-one-container-hosting.md) | One-container hosting: files in Postgres, the worker in the API process, Redis optional | Accepted |
| [0018](0018-hardening-after-review.md) | Hardening after a review: fenced jobs, short transactions, metered cancels, stricter guards | Accepted |
