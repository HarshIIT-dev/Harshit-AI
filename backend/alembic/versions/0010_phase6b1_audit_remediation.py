"""Phase 6B.1: Enforce DB-level self-referential parent_milestone_id integrity.

Revision ID: 0010_phase6b1_audit_remediation
Revises: 0009_phase6b_goal_intelligence
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_phase6b1_audit_remediation"
down_revision: str | Sequence[str] | None = "0009_phase6b_goal_intelligence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Validate existing milestone parent links and add DB-level composite FK + check."""
    bind = op.get_bind()

    self_parent_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM goal_milestones "
            "WHERE parent_milestone_id IS NOT NULL AND parent_milestone_id = id"
        )
    ).scalar_one()
    if self_parent_count:
        raise RuntimeError(
            f"Cannot apply 0010 migration: {self_parent_count} self-parented milestone(s) exist."
        )

    orphan_parent_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM goal_milestones c "
            "WHERE c.parent_milestone_id IS NOT NULL "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM goal_milestones p "
            "  WHERE p.id = c.parent_milestone_id "
            "    AND p.goal_id = c.goal_id "
            "    AND p.user_id = c.user_id"
            ")"
        )
    ).scalar_one()
    if orphan_parent_count:
        raise RuntimeError(
            f"Cannot apply 0010 migration: {orphan_parent_count} milestone(s) have invalid "
            "or cross-goal/cross-user parent_milestone_id references."
        )

    with op.batch_alter_table(
        "goal_milestones",
        naming_convention={"ck": "%(constraint_name)s", "fk": "%(constraint_name)s"},
    ) as batch_op:
        batch_op.create_check_constraint(
            "goal_milestone_no_self_parent",
            "parent_milestone_id IS NULL OR parent_milestone_id != id",
        )
        batch_op.create_foreign_key(
            "fk_goal_milestones_parent_owner",
            "goal_milestones",
            ["parent_milestone_id", "goal_id", "user_id"],
            ["id", "goal_id", "user_id"],
            ondelete="CASCADE",
        )


def downgrade() -> None:
    """Remove Phase 6B.1 parent_milestone_id DB constraints."""
    with op.batch_alter_table(
        "goal_milestones",
        naming_convention={"ck": "%(constraint_name)s", "fk": "%(constraint_name)s"},
    ) as batch_op:
        batch_op.drop_constraint("fk_goal_milestones_parent_owner", type_="foreignkey")
        batch_op.drop_constraint("goal_milestone_no_self_parent", type_="check")
