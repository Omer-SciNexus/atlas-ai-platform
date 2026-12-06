"""Indexes for taking over stale ingestion jobs and for deleting a tenant.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every poll looks for a job left "running" by a dead worker. Without this index that
    # query would read the whole job history; with it, only the few running jobs.
    op.create_index(
        "ix_ingestion_jobs_stale",
        "ingestion_jobs",
        ["locked_at", "id"],
        postgresql_where=sa.text("status = 'running'"),
    )
    # Deleting a tenant cascades to these tables. Without an index on tenant_id, each
    # cascade reads the whole table.
    op.create_index("ix_ingestion_jobs_tenant_id", "ingestion_jobs", ["tenant_id"])
    op.create_index("ix_document_blobs_tenant_id", "document_blobs", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_document_blobs_tenant_id", table_name="document_blobs")
    op.drop_index("ix_ingestion_jobs_tenant_id", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_stale", table_name="ingestion_jobs")
