"""Allow "cancelled" as a model call status, for answers the client stopped while they streamed.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The provider has already spent the tokens of a stopped answer, so the call is still
    # metered, with an estimate, under its own status.
    op.drop_constraint("ck_llm_usage_status_valid", "llm_usage", type_="check")
    op.create_check_constraint(
        "ck_llm_usage_status_valid",
        "llm_usage",
        "status IN ('ok', 'error', 'cached', 'cancelled')",
    )


def downgrade() -> None:
    # The old constraint does not know "cancelled"; such calls are kept as errors so their
    # tokens still count.
    op.execute("UPDATE llm_usage SET status = 'error' WHERE status = 'cancelled'")
    op.drop_constraint("ck_llm_usage_status_valid", "llm_usage", type_="check")
    op.create_check_constraint(
        "ck_llm_usage_status_valid",
        "llm_usage",
        "status IN ('ok', 'error', 'cached')",
    )
