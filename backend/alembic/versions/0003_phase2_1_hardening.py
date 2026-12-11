"""Phase 2.1 audit hardening: approval expires_at and unique (plan_id, step_key).

Revision ID: 0003_phase2_1_hardening
Revises: 0002_phase2_orchestration
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_phase2_1_hardening"
down_revision: str | Sequence[str] | None = "0002_phase2_orchestration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add approval_requests.expires_at and unique (plan_id, step_key) constraint."""
    with op.batch_alter_table("approval_requests") as batch_op:
        batch_op.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table("plan_steps") as batch_op:
        batch_op.create_unique_constraint(
            "uq_plan_steps_plan_id_step_key", ["plan_id", "step_key"]
        )


def downgrade() -> None:
    """Revert Phase 2.1 hardening schema additions."""
    with op.batch_alter_table("plan_steps") as batch_op:
        batch_op.drop_constraint("uq_plan_steps_plan_id_step_key", type_="unique")

    with op.batch_alter_table("approval_requests") as batch_op:
        batch_op.drop_column("expires_at")
