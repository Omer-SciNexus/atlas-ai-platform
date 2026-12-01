"""Agent runs, their actions (with human approval), and the connector outbox.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("agent_runs", "agent_actions", "connector_outbox")


def upgrade() -> None:
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("owner_sub", sa.String(255), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        # The conversation with the model so far: what a paused run resumes from.
        sa.Column("messages", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("awaiting", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("steps", sa.Integer(), server_default="0", nullable=False),
        sa.Column("final_answer", sa.Text(), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('running', 'awaiting_approval', 'completed', 'failed')",
            name="ck_agent_runs_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_agent_runs_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_runs"),
    )
    op.create_index(
        "ix_agent_runs_tenant_created", "agent_runs", ["tenant_id", sa.text("created_at DESC")]
    )

    op.create_table(
        "agent_actions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("tool", sa.String(60), nullable=False),
        sa.Column("tool_call_id", sa.String(100), nullable=False),
        sa.Column("risk", sa.String(10), nullable=False),
        sa.Column("arguments", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        # Personal data found in an outbound action's text, by kind.
        sa.Column("dlp", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("decided_by", sa.String(255), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.String(500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("risk IN ('read', 'write')", name="ck_agent_actions_risk_valid"),
        sa.CheckConstraint(
            "status IN ('executed', 'failed', 'pending_approval', 'approved', 'rejected', 'blocked')",
            name="ck_agent_actions_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_agent_actions_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["agent_runs.id"],
            name="fk_agent_actions_run_id_agent_runs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_actions"),
    )
    op.create_index("ix_agent_actions_run_id", "agent_actions", ["run_id", "id"])
    op.create_index(
        "ix_agent_actions_pending",
        "agent_actions",
        ["tenant_id", "created_at"],
        postgresql_where=sa.text("status = 'pending_approval'"),
    )

    op.create_table(
        "connector_outbox",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("action_id", sa.BigInteger(), nullable=True),
        sa.Column("connector", sa.String(30), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        # "sandbox" (recorded only) or "webhook" (also sent).
        sa.Column("delivery", sa.String(20), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_connector_outbox_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["action_id"],
            ["agent_actions.id"],
            name="fk_connector_outbox_action_id_agent_actions",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_connector_outbox"),
    )

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = app_current_tenant()) "
            "WITH CHECK (tenant_id = app_current_tenant())"
        )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_app') THEN
                GRANT SELECT, INSERT, UPDATE ON agent_runs TO atlas_app;
                GRANT SELECT, INSERT, UPDATE ON agent_actions TO atlas_app;
                REVOKE DELETE, TRUNCATE ON agent_runs, agent_actions FROM atlas_app;
                -- What left Atlas is a record: append-only.
                GRANT SELECT, INSERT ON connector_outbox TO atlas_app;
                REVOKE UPDATE, DELETE, TRUNCATE ON connector_outbox FROM atlas_app;
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    op.drop_table("connector_outbox")
    op.drop_table("agent_actions")
    op.drop_table("agent_runs")
