-- Creates the runtime role atlas_app on a managed Postgres (Neon) and gives it its grants.
-- Runs as the owner role, before migrations. Safe to run again: it only creates what is missing
-- and sets the password each time.
--
--   psql "$OWNER_URL" -v ON_ERROR_STOP=1 \
--        -v app_password="$ATLAS_APP_DB_PASSWORD" -v owner_role=atlas \
--        -f infra/neon/bootstrap.sql
--
-- Why SQL and not the Neon console or Terraform: roles created there become members of
-- neon_superuser, which can bypass row-level security. atlas_app must not, because tenant
-- isolation depends on RLS (ADR 0002). A role created here with SQL is an ordinary role.
--
-- This is the managed-database version of services/api/scripts/db_roles.sql, which is for the
-- local database and has a fixed password.

\set ON_ERROR_STOP on

\if :{?app_password}
\else
  DO $$ BEGIN RAISE EXCEPTION 'Set the atlas_app password: psql -v app_password=...'; END $$;
\endif
\if :{?owner_role}
\else
  \set owner_role atlas
\endif

-- psql variables are not expanded inside DO blocks, so the statements are built with
-- format() and run with \gexec. %L quotes the password as a literal.
SELECT format(
    'CREATE ROLE atlas_app LOGIN PASSWORD %L NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION',
    :'app_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_app')
\gexec

-- Keeps the password in step with the secret. Only LOGIN and PASSWORD are set here: a role
-- that is not a superuser may not name SUPERUSER or BYPASSRLS in ALTER ROLE, even to turn
-- them off. The check at the end catches a role that has them.
SELECT format('ALTER ROLE atlas_app WITH LOGIN PASSWORD %L', :'app_password')
\gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO atlas_app', current_database())
\gexec
GRANT USAGE ON SCHEMA public TO atlas_app;

-- Tables, sequences and functions the owner creates later are usable by the app role.
-- The migrations then narrow these grants table by table.
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO atlas_app;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO atlas_app;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role" IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO atlas_app;

-- Stop here if atlas_app could get around row-level security in any way: as a superuser,
-- with BYPASSRLS, through membership in a role that has either (SET ROLE), through
-- membership in the owner role, or by owning a table.
DO $$
DECLARE
    problem text;
BEGIN
    SELECT CASE
        WHEN r.rolsuper THEN 'is a superuser'
        WHEN r.rolbypassrls THEN 'has BYPASSRLS'
        WHEN EXISTS (
            SELECT 1 FROM pg_roles m
            WHERE m.oid <> r.oid
              AND (m.rolsuper OR m.rolbypassrls)
              AND pg_has_role(r.oid, m.oid, 'MEMBER')
        ) THEN 'is a member of a role that can bypass RLS'
        WHEN EXISTS (
            SELECT 1 FROM pg_class c WHERE c.relowner = r.oid
        ) THEN 'owns tables'
    END
    INTO problem
    FROM pg_roles r
    WHERE r.rolname = 'atlas_app';

    IF problem IS NOT NULL THEN
        RAISE EXCEPTION 'atlas_app % : row-level security would not apply to it', problem;
    END IF;
END
$$;

-- Owner membership is checked by name, so it is outside the DO block.
SELECT pg_has_role('atlas_app', :'owner_role', 'MEMBER') AS app_is_owner_member \gset
\if :app_is_owner_member
  DO $$ BEGIN RAISE EXCEPTION 'atlas_app is a member of the owner role: row-level security would not apply to it'; END $$;
\endif

\echo 'atlas_app is ready: no superuser, no BYPASSRLS, not an owner.'
