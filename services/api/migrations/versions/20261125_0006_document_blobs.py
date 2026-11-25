"""Uploaded files stored in Postgres, for hosting without a shared disk.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_blobs",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_document_blobs_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("document_id", name="pk_document_blobs"),
    )
    # Files are read whole and never searched; keep them out of the main heap pages.
    op.execute("ALTER TABLE document_blobs ALTER COLUMN data SET STORAGE EXTERNAL")

    op.execute("ALTER TABLE document_blobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE document_blobs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON document_blobs "
        "USING (tenant_id = app_current_tenant()) WITH CHECK (tenant_id = app_current_tenant())"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'atlas_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON document_blobs TO atlas_app;
                REVOKE TRUNCATE ON document_blobs FROM atlas_app;
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    op.drop_table("document_blobs")
