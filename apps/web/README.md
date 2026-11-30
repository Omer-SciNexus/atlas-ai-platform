# Atlas web

The web app for Atlas. Next.js (App Router), React, TypeScript and Tailwind CSS.
To run it with the API and its dependencies, see the quickstart in the [root README](../../README.md).

## Pages

| Path | Needs | Purpose |
|---|---|---|
| `/ask` | `documents:read` | Ask a question; the answer streams in with a numbered citation after each statement. Selecting a citation opens the passage with the quote highlighted. Conversations are saved: the list (a column on wide screens, a drawer on small ones) opens or deletes them, and follow-up questions keep the context. |
| `/documents` | `documents:read` | The organization's documents and their ingestion status. Upload and delete need `documents:write`. |
| `/search` | `documents:read` | The passages retrieval finds for a query, with no model call. Hybrid, vector or keyword search, with the reranker and the time of each step shown. |
| `/analytics` | `analytics:query` | Ask a question about customers, accounts and transactions. Shows the answer as a chart and a table, and the checked, read-only SQL that produced it. |
| `/agents` | `agents:run` | Give an agent a goal and follow its steps on a timeline. Write actions (a Slack message, a CRM note) wait for approval; deciding needs `agents:approve`, and the person who started the run cannot approve it. `?run=<id>` opens one run. |
| `/usage` | `audit:read` | Model calls of the organization: tokens against the daily budget, errors, cache hits, per model and per purpose, and the order models are tried in. |
| `/audit` | `audit:read` | The audit log, newest first. |
| `/auth/callback` | none | Finishes sign-in. |

The app hides what a role cannot do (a viewer sees no upload area and no audit link). That is
for convenience only: the API checks the permission on every request. On a phone the bottom bar
holds Ask, Documents, Analytics and Agents; the other pages are under "More".

## How it works

- **Sign-in runs in the browser.** The app is a public OpenID Connect client: authorization
  code flow with PKCE, no client secret. Tokens are kept in `sessionStorage` and sent straight
  to the API; the Next.js server never sees them. The reasons are in
  [ADR 0008](../../docs/adr/0008-web-app-signs-in-from-the-browser.md).
- **Answers are read from a `fetch` stream.** `/v1/ask` is a POST with an Authorization header,
  which the browser's `EventSource` cannot send, so `src/lib/api/sse.ts` parses the
  server-sent events itself.
- **An answer is a list of segments,** each with the quotes that support it. The page renders
  the citation numbers from that structure; it never parses markers out of the answer text.
- **Conversations are stored by the API.** The first event of an answer (`conversation`)
  carries the conversation's id and the question used for retrieval. The thread keeps the id
  and sends it with each follow-up, which the API rewrites into a standalone question before
  it searches; when the rewrite differs from what was typed, the page shows "Searched for: …".
  The thread lives above the pages, so an answer keeps streaming while the user looks at
  another page. A stored conversation is rebuilt into the same turns (`turnsFromMessages`).
- **Errors show the wait.** A 429 answer carries `Retry-After`; the client turns it into
  "Try again in N seconds" (or minutes or hours, for the daily budget).
- **Charts are plain SVG** (`src/components/chart.tsx`, scales in `src/lib/chart.ts`). The
  palette stays neutral, because the accent color is kept for citations. Each chart is one
  image for screen readers, and a table with the same values is always on the page.
- **Agent runs are synchronous.** Starting a run, or deciding an action, can take up to a
  minute, so the page shows a working state with the elapsed time. A run is reloaded every two
  seconds while it works. Approve and Reject are disabled, with the reason, for a role without
  `agents:approve` and for the person who started the run (compared by the `sub` of the ID
  token, because `/v1/me` returns the user's id, not the subject).
- **Server data goes through TanStack Query.** The document list polls every two seconds while
  a document is being ingested, and stops when all are ready or failed.
- **Light and dark themes** come from CSS variables switched by a class on `<html>`.
- **A Content-Security-Policy with a nonce** is set per request by `src/proxy.ts` (the policy
  itself is in `src/lib/csp.ts`). Scripts run only with the request's nonce; the browser may
  connect only to this app, the API and the identity provider. Pages cannot be framed, except
  `/auth/callback` by this app (a silent token renewal without a refresh token uses a hidden
  iframe). A nonce needs a page rendered per request, so every page is dynamic.

## Layout

```
src/app/              routes: (app)/ needs sign-in; auth/callback finishes it
src/proxy.ts          the Content-Security-Policy, with a new nonce per request
src/components/       shell, sign-in screen, SVG chart, shared UI
src/features/ask/     thread state (thread.ts), conversations, composer, answer, sources panel
src/features/documents/  upload area, document list
src/features/search/  passage search and its modes
src/features/analytics/  data questions: result, chart data, table, SQL
src/features/agents/  goal, runs, run timeline, approval card
src/features/usage/   model usage, budget and routing
src/features/audit/   audit log
src/lib/api/          API client, types, SSE parser, query hooks
src/lib/auth/         OpenID Connect sign-in
public/images/        illustrations
```

## Development

```bash
pnpm install          # from the repository root
pnpm web:dev          # http://localhost:3000
pnpm web:test         # unit tests (Vitest)
pnpm web:lint         # ESLint and the TypeScript check
pnpm web:build        # production build
```

## Configuration

All settings are public (they are compiled into the browser bundle) and have local defaults.
Copy `.env.example` to `.env.local` to change them.

| Setting | Default | Meaning |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` | The Atlas API |
| `NEXT_PUBLIC_OIDC_AUTHORITY` | `http://localhost:8080/realms/atlas` | The identity provider's issuer URL |
| `NEXT_PUBLIC_OIDC_CLIENT_ID` | `atlas-web` | The public client registered for this app |
| `NEXT_PUBLIC_OIDC_AUDIENCE` | none | The API identifier, sent as `audience` at sign-in. Auth0 needs it to issue an access token for the API; Keycloak does not |

The API must list this app's origin in `ATLAS_CORS_ORIGINS`, and the identity provider must
allow `<origin>/auth/callback` as a redirect URI.
