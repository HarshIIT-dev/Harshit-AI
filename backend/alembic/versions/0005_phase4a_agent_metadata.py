"""Phase 4A: add metadata_json to agent_runs for provider latency, retries, and correlation ID.

Revision ID: 0005_phase4a_agent_metadata
Revises: 0004_phase3a_approval_ledger
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_phase4a_agent_metadata"
down_revision: str | Sequence[str] | None = "0004_phase3a_approval_ledger"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Add metadata_json column to agent_runs."""
    with op.batch_alter_table("agent_runs") as batch_op:
        batch_op.add_column(
            sa.Column(
                "metadata_json",
                JSONType,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )


def downgrade() -> None:
    """Drop metadata_json column from agent_runs."""
    with op.batch_alter_table("agent_runs") as batch_op:
        batch_op.drop_column("metadata_json")
