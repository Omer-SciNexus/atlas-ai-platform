# 0017. One-container hosting: files in Postgres, the worker in the API process, Redis optional

Status: accepted (2026-12-02).

## Context

Phase 7 deploys Atlas on free services with no card. Free hosts give one container with no
shared disk, and they do not include a Redis. The local setup assumes three things those
hosts do not have: a directory shared by the API and the worker for uploaded files
([0005](0005-job-queue-in-postgres.md)), a second process for the worker
([0001](0001-modular-monolith-and-worker.md)), and Redis for the gateway's counters
([0012](0012-llm-gateway.md)).

## Decision

Three settings make one container enough. The defaults keep the local setup unchanged.

- `ATLAS_BLOB_STORE=postgres` keeps uploaded files in the `document_blobs` table instead of
  on disk. The table has row-level security like every other tenant table, and keys are
  built only from UUIDs.
- `ATLAS_EMBEDDED_WORKER=true` runs the ingestion worker as a task inside the API process. It
  is the same worker code and the same Postgres queue, so the worker can move back to its
  own process by changing one setting.
- `ATLAS_REDIS_URL=` (empty) keeps rate limits, budgets and the reply cache in the process.
  Daily budgets are still checked against the `llm_usage` table, so a restart does not reset
  them.

`ATLAS_OIDC_ROLES_CLAIM` also lets an identity provider without Keycloak's role structure
(Auth0 Free) put roles in one flat claim.

## Consequences

- One container and one free Postgres database run the whole API.
- Files count against the database's storage. Uploads are limited to 25 MB, which is fine
  for a demo but not for a real document library; object storage would replace this.
- Parsing and embedding share the process with requests, so a large PDF can slow answers
  for a moment.
- In-process counters are per instance. With more than one instance, rate limits multiply
  by the number of instances, and Redis must be turned back on.
- The host for the API is chosen in phase 7; these settings do not depend on which one.
