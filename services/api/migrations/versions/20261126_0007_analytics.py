"""Analytics schema (customers, accounts, transactions) and the read-only query role.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-26

Questions in plain language become SQL written by a model (docs/adr/0015). That SQL runs as
``atlas_analytics``: a role that cannot log in, can read only the tables in this schema, and
is still filtered by row-level security. The API's role switches to it for one read-only
transaction at a time.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("customers", "accounts", "transactions")


def upgrade() -> None:
    op.execute("CREATE SCHEMA analytics")
    op.execute(
        """
        CREATE TABLE analytics.customers (
            id          integer NOT NULL,
            tenant_id   uuid    NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            name        text    NOT NULL,
            segment     text    NOT NULL
                CHECK (segment IN ('retail', 'small_business', 'corporate')),
            region      text    NOT NULL,
            risk_rating text    NOT NULL CHECK (risk_rating IN ('low', 'medium', 'high')),
            joined_on   date    NOT NULL,
            PRIMARY KEY (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE analytics.accounts (
            id           integer       NOT NULL,
            tenant_id    uuid          NOT NULL,
            customer_id  integer       NOT NULL,
            product      text          NOT NULL CHECK (product IN
                ('checking', 'savings', 'credit_card', 'mortgage', 'business_loan')),
            status       text          NOT NULL CHECK (status IN ('open', 'closed', 'frozen')),
            opened_on    date          NOT NULL,
            closed_on    date,
            balance      numeric(14,2) NOT NULL,
            credit_limit numeric(14,2),
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, customer_id)
                REFERENCES analytics.customers (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        """
        CREATE TABLE analytics.transactions (
            id          bigint        NOT NULL,
            tenant_id   uuid          NOT NULL,
            account_id  integer       NOT NULL,
            posted_at   timestamptz   NOT NULL,
            amount      numeric(12,2) NOT NULL,
            currency    char(3)       NOT NULL DEFAULT 'USD',
            category    text          NOT NULL,
            merchant    text,
            channel     text          NOT NULL
                CHECK (channel IN ('card', 'ach', 'wire', 'atm', 'branch', 'online')),
            is_flagged  boolean       NOT NULL DEFAULT false,
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, account_id)
                REFERENCES analytics.accounts (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX ix_transactions_time ON analytics.transactions (tenant_id, posted_at)")
    op.execute(
        "CREATE INDEX ix_transactions_account ON analytics.transactions (tenant_id, account_id)"
    )
    op.execute("CREATE INDEX ix_accounts_customer ON analytics.accounts (tenant_id, customer_id)")

    for table in TABLES:
        op.execute(f"ALTER TABLE analytics.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE analytics.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON analytics.{table} "
            "USING (tenant_id = app_current_tenant()) "
            "WITH CHECK (tenant_id = app_current_tenant())"
        )

    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_analytics') THEN
                CREATE ROLE atlas_analytics NOLOGIN NOSUPERUSER NOBYPASSRLS
                    NOCREATEDB NOCREATEROLE NOINHERIT;
            END IF;
        END
        $$
        """
    )
    op.execute("GRANT USAGE ON SCHEMA analytics TO atlas_analytics")
    op.execute("GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO atlas_analytics")
    op.execute("GRANT EXECUTE ON FUNCTION app_current_tenant() TO atlas_analytics")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_app') THEN
                -- The API may switch to the role (SET ROLE) but does not gain its rights in
                -- its own transactions (INHERIT FALSE): analytics tables are read only
                -- through the guarded query path.
                GRANT atlas_analytics TO atlas_app WITH INHERIT FALSE, SET TRUE;
                -- The demo data loader writes as the owner; the API never writes here.
                REVOKE ALL ON ALL TABLES IN SCHEMA analytics FROM atlas_app;
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP SCHEMA analytics CASCADE")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_analytics') THEN
                DROP OWNED BY atlas_analytics;
                DROP ROLE atlas_analytics;
            END IF;
        END
        $$
        """
    )
