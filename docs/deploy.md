# Deploying Atlas for free

Atlas runs on four free services. None of them needs a card.

| Part | Service | Address |
|---|---|---|
| API and ingestion worker, one container | [Render](https://render.com) free web service | `https://atlas-api.onrender.com` |
| Postgres with pgvector | [Neon](https://neon.tech) free plan | private |
| Sign-in (replaces Keycloak) | [Auth0](https://auth0.com) free plan | `https://<tenant>.us.auth0.com` |
| Web app | [Vercel](https://vercel.com) Hobby plan | `https://<project>.vercel.app` |

The API runs as one container: uploaded files are kept in Postgres, the worker runs inside the
API process, and Redis is off ([ADR 0017](adr/0017-one-container-hosting.md)).

Follow the steps in order. Each one gives you a value that a later step needs. Write the
values down as you go:

```text
NEON_HOST          ep-....us-west-2.aws.neon.tech
NEON_OWNER         neondb_owner            (and its password)
ATLAS_APP_PASSWORD (you choose it in step 1)
AUTH0_DOMAIN       <tenant>.us.auth0.com
API_URL            https://atlas-api.onrender.com
WEB_URL            https://<project>.vercel.app
```

## 0. Before you start

- Render and Vercel build from GitHub, so push the branch you want to deploy.
- Sign up for Render, Neon, Auth0 and Vercel with your GitHub account.
- Keep your Groq and Voyage keys ready. The `.env` at the repository root has them.

## 1. Database (Neon)

1. Create a project. Choose **AWS US East 2 (Ohio)**, the region of the Render service in
   `render.yaml`, and the newest Postgres version. Another region works too, if the Render
   service is moved to the matching one (Oregon is AWS US West 2).
2. Open **Connect**. Turn **Connection pooling off** to get the direct host (it has no
   `-pooler` in its name). Copy the connection string. It looks like:
   `postgresql://neondb_owner:<password>@ep-....us-west-2.aws.neon.tech/neondb?sslmode=require`
3. Create the runtime role `atlas_app`. Do this with SQL, not in the Neon console, because
   roles made in the console can get around row-level security. Choose a long password for
   `atlas_app`. Docker runs `psql` for you, so you do not need to install it (PowerShell, from
   the repository root):

   ```powershell
   Get-Content infra/neon/bootstrap.sql | docker run --rm -i pgvector/pgvector:pg16 `
     psql "postgresql://neondb_owner:<password>@<NEON_HOST>/neondb?sslmode=require" `
     -v app_password=<ATLAS_APP_PASSWORD> -v owner_role=neondb_owner -f -
   ```

4. Atlas needs the two connection strings in another form: `postgresql+asyncpg://` at the
   start, and only `?ssl=require` at the end (asyncpg does not accept `sslmode` or
   `channel_binding`).

   ```text
   owner:   postgresql+asyncpg://neondb_owner:<password>@<NEON_HOST>/neondb?ssl=require
   runtime: postgresql+asyncpg://atlas_app:<ATLAS_APP_PASSWORD>@<NEON_HOST>/neondb?ssl=require
   ```

## 2. Tables and demo data

Run these from your computer, in the same PowerShell window. They use your local `.env`
for the Voyage key, and the two variables below send everything to Neon instead of the local
database.

```powershell
$env:ATLAS_MIGRATION_DATABASE_URL = "<owner URL from step 1.4>"
$env:ATLAS_DATABASE_URL = "<runtime URL from step 1.4>"
pnpm db:migrate          # tables, row-level security, roles
pnpm db:seed             # the two demo companies: Acme Financial and Globex
pnpm db:seed:analytics   # customers, accounts and transactions for the data questions
pnpm demo:corpus         # the eight bank documents, embedded with Voyage
```

`demo:corpus` waits and retries when Voyage's free rate limit is reached. That is normal.
Close the window afterwards, so later local commands use the local database again.

## 3. Sign-in (Auth0)

1. Create a tenant. Its domain (`<tenant>.us.auth0.com`) is your `AUTH0_DOMAIN`.
2. **Applications > APIs > Create API.** Name `Atlas API`, identifier
   `https://api.atlas.demo`, signing algorithm **RS256**.
3. **Applications > Applications > Create Application**, type **Single Page Application**,
   name `Atlas Web`. Copy its **Client ID**. The URLs are filled in at step 6.
4. **Actions > Library > Create Action** (trigger **Login / Post Login**). Paste the code
   from [`infra/auth0/atlas-claims.js`](../infra/auth0/atlas-claims.js), **Deploy**, then add
   it to the **Post Login** flow (**Actions > Triggers > post-login**).
5. **Settings > Advanced:** turn on **RP-Initiated Logout End Session Endpoint Discovery**, so
   the sign-out button works.
6. **User Management > Users > Create User** (connection
   `Username-Password-Authentication`). Auth0 requires strong passwords, so the local demo
   passwords (`alice`/`alice`) do not work here. For each user, set **app_metadata** on the
   user's page:

   | User | app_metadata |
   |---|---|
   | alice@acme.test | `{ "tenant_id": "3f6c1c2e-8a4b-4f0e-9d51-2b7a6c1e0a01", "roles": ["admin"] }` |
   | dave@acme.test | `{ "tenant_id": "3f6c1c2e-8a4b-4f0e-9d51-2b7a6c1e0a01", "roles": ["editor"] }` |
   | bob@acme.test | `{ "tenant_id": "3f6c1c2e-8a4b-4f0e-9d51-2b7a6c1e0a01", "roles": ["viewer"] }` |
   | carol@globex.test | `{ "tenant_id": "9b2d7e4a-1c3f-4a8b-b6e2-5d4f3a2c1b02", "roles": ["owner"] }` |

   An agent action needs a second person to approve it, so create at least two Acme users who
   can approve (alice and dave).

## 4. API (Render)

1. **New > Blueprint**, choose the repository and branch. Render reads
   [`render.yaml`](../render.yaml) and creates the `atlas-api` service on the free plan.
2. Render asks for the values marked `sync: false`:

   | Variable | Value |
   |---|---|
   | `ATLAS_DATABASE_URL` | the runtime URL from step 1.4 |
   | `ATLAS_MIGRATION_DATABASE_URL` | the owner URL from step 1.4 |
   | `ATLAS_OIDC_ISSUER` | `https://<AUTH0_DOMAIN>/` (with the slash at the end) |
   | `ATLAS_OIDC_JWKS_URL` | `https://<AUTH0_DOMAIN>/.well-known/jwks.json` |
   | `ATLAS_CORS_ORIGINS` | `["https://<project>.vercel.app"]` (you can fix it at step 6) |
   | `ATLAS_VOYAGE_API_KEY` | your Voyage key |
   | `ATLAS_GROQ_API_KEY` | your Groq key |

3. Wait for the first deploy (about 5 to 10 minutes). Then open
   `<API_URL>/readyz`. It should show `{"status":"ok", ... "database":"ok" ...}`, and
   `<API_URL>/docs` shows the API reference.

## 5. Web app (Vercel)

1. **Add New > Project**, import the repository.
2. **Root Directory:** `apps/web`. Vercel finds Next.js and pnpm by itself.
3. **Environment Variables** (all four are public, they are compiled into the page):

   | Variable | Value |
   |---|---|
   | `NEXT_PUBLIC_API_URL` | `<API_URL>` |
   | `NEXT_PUBLIC_OIDC_AUTHORITY` | `https://<AUTH0_DOMAIN>` |
   | `NEXT_PUBLIC_OIDC_CLIENT_ID` | the Client ID from step 3.3 |
   | `NEXT_PUBLIC_OIDC_AUDIENCE` | `https://api.atlas.demo` |

4. **Deploy.** The address Vercel shows is your `WEB_URL`. You can change the project name
   (and so the address) under **Settings > General** and then **Domains**.

## 6. Connect the parts

1. In Auth0, open the `Atlas Web` application and set:
   - **Allowed Callback URLs:** `<WEB_URL>/auth/callback`
   - **Allowed Logout URLs:** `<WEB_URL>/`
   - **Allowed Web Origins:** `<WEB_URL>`
2. In Render, check that `ATLAS_CORS_ORIGINS` is `["<WEB_URL>"]`. Saving a change redeploys
   the service.
3. Open `<WEB_URL>`, sign in as alice, and try the questions on the Search and Ask pages.

## Limits of the free plans

- **Render sleeps** after 15 minutes without requests. The next request waits 30 to 60
  seconds while it starts. Open the site a minute before you show it to someone.
- **Render has 750 free hours a month** for all free services together. One service that
  sleeps when nobody uses it stays well under that.
- **Voyage without a card allows about 3 requests a minute.** Each search or question uses
  one. Adding a card on Voyage raises the limit; the 200M free tokens still apply.
- **Neon's free plan has 0.5 GB.** The demo data uses a small part of it. Uploaded files are
  stored in the database too, and are limited to 25 MB each.
- **Groq's free plan has daily limits per model.** When the main model is busy, Atlas falls
  back to `openai/gpt-oss-20b`.

## When something does not work

| What you see | Likely cause |
|---|---|
| Render deploy fails with `Default database credentials are not allowed` | `ATLAS_DATABASE_URL` or `ATLAS_MIGRATION_DATABASE_URL` is not set. |
| `/readyz` shows `"database":"error"` | The URL still has `sslmode=`, uses the `-pooler` host, or the password is wrong. |
| Sign-in works, but every API call returns 401 | `ATLAS_OIDC_ISSUER` has no slash at the end, or `NEXT_PUBLIC_OIDC_AUDIENCE` is missing. |
| API calls return 401 `Token has no valid tenant` | The user has no `tenant_id` in app_metadata, or the Action is not in the Post Login flow. The Action gives users who signed up themselves the demo company (`DEMO_TENANT_ID`) as `editor`; with `DEMO_TENANT_ID` set to `null` they get nothing. |
| The browser console shows a CORS error | `ATLAS_CORS_ORIGINS` does not match `WEB_URL` exactly (no slash at the end). |
| Auth0 says `Callback URL mismatch` | The Allowed Callback URLs in step 6.1 do not match `WEB_URL`. |
| Ask returns "The model rejected the request" | The Groq key is wrong, or Groq's daily limit is used up. |
