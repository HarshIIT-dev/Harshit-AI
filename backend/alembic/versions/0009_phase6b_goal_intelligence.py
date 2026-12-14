"""Phase 6B: Goal Intelligence version, milestone criteria/dependencies, and goal_proposals.

Revision ID: 0009_phase6b_goal_intelligence
Revises: 0008_phase5d_memory_fts
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_phase6b_goal_intelligence"
down_revision: str | Sequence[str] | None = "0008_phase5d_memory_fts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add Goal.version, GoalMilestone criteria/evidence/weight, dependencies, and proposals."""
    bind = op.get_bind()
    op.add_column(
        "goals",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    if bind.dialect.name == "postgresql":
        op.create_check_constraint("goal_version_positive", "goals", "version >= 1")
    insp = sa.inspect(bind)
    existing_checks = insp.get_check_constraints("goal_milestones")
    status_ck_names = [
        ck["name"]
        for ck in existing_checks
        if ck.get("name") and "skipped" in str(ck.get("sqltext", ""))
    ]
    if bind.dialect.name == "postgresql":
        for ck_name in status_ck_names:
            op.execute(
                sa.text(f'ALTER TABLE goal_milestones DROP CONSTRAINT IF EXISTS "{ck_name}"')
            )

    with op.batch_alter_table(
        "goal_milestones",
        naming_convention={"ck": "%(constraint_name)s"},
    ) as batch_op:
        batch_op.add_column(sa.Column("parent_milestone_id", sa.Uuid(), nullable=True))
        batch_op.add_column(
            sa.Column("weight", sa.Float(), nullable=False, server_default="1.0")
        )
        batch_op.add_column(
            sa.Column("success_criteria_json", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(
            sa.Column(
                "evidence_status",
                sa.String(length=32),
                nullable=False,
                server_default="none",
            )
        )
        batch_op.add_column(
            sa.Column("evidence_json", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(
            sa.Column("estimated_effort_hours", sa.Float(), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "provenance_type",
                sa.String(length=32),
                nullable=False,
                server_default="user_stated",
            )
        )
        if bind.dialect.name != "postgresql":
            for ck_name in status_ck_names:
                batch_op.drop_constraint(
                    ck_name.removeprefix("ck_goal_milestones_"), type_="check"
                )
        batch_op.create_check_constraint(
            "goal_milestone_status",
            "status IN ('pending', 'in_progress', 'blocked', 'completed', 'skipped')",
        )
        batch_op.create_check_constraint(
            "goal_milestone_evidence_status",
            "evidence_status IN ('none', 'awaiting_evidence', 'ready_for_review', 'verified')",
        )
        batch_op.create_check_constraint("goal_milestone_weight_non_negative", "weight >= 0.0")
        batch_op.create_unique_constraint("uq_goal_milestones_id_user", ["id", "user_id"])
        batch_op.create_unique_constraint(
            "uq_goal_milestones_id_goal_user", ["id", "goal_id", "user_id"]
        )

    op.create_table(
        "goal_milestone_dependencies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("goal_id", sa.Uuid(), nullable=False),
        sa.Column("milestone_id", sa.Uuid(), nullable=False),
        sa.Column("depends_on_milestone_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "milestone_id != depends_on_milestone_id", name="goal_milestone_no_self_dep"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["milestone_id", "goal_id", "user_id"],
            ["goal_milestones.id", "goal_milestones.goal_id", "goal_milestones.user_id"],
            ondelete="CASCADE",
            name="fk_goal_dep_milestone_owner",
        ),
        sa.ForeignKeyConstraint(
            ["depends_on_milestone_id", "goal_id", "user_id"],
            ["goal_milestones.id", "goal_milestones.goal_id", "goal_milestones.user_id"],
            ondelete="CASCADE",
            name="fk_goal_dep_prereq_owner",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "milestone_id", "depends_on_milestone_id", name="uq_goal_milestone_dep_pair"
        ),
    )
    op.create_index(
        "ix_goal_milestone_deps_goal", "goal_milestone_dependencies", ["goal_id", "user_id"]
    )

    op.create_table(
        "goal_proposals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("goal_id", sa.Uuid(), nullable=False),
        sa.Column("goal_version_at_creation", sa.Integer(), nullable=False),
        sa.Column("proposal_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("model_provider", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("correlation_id", sa.String(length=128), nullable=True),
        sa.Column("proposal_json", sa.JSON(), nullable=False),
        sa.Column("validation_summary_json", sa.JSON(), nullable=False),
        sa.Column("missing_information_json", sa.JSON(), nullable=False),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('DRAFTED', 'VALIDATING', 'READY_FOR_REVIEW', 'APPROVED', "
            "'REJECTED', 'EXPIRED', 'APPLIED', 'FAILED')",
            name="goal_proposal_status",
        ),
        sa.CheckConstraint("proposal_version >= 1", name="goal_proposal_version_positive"),
        sa.CheckConstraint(
            "goal_version_at_creation >= 1", name="goal_proposal_goal_version_positive"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["goal_id", "user_id"],
            ["goals.id", "goals.user_id"],
            ondelete="CASCADE",
            name="fk_goal_proposals_goal_user",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_goal_proposals_user_goal_status", "goal_proposals", ["user_id", "goal_id", "status"]
    )
    op.create_index(
        "ix_goal_proposals_goal_created", "goal_proposals", ["goal_id", "created_at"]
    )


def downgrade() -> None:
    """Revert Phase 6B goal intelligence tables and columns."""
    op.drop_index("ix_goal_proposals_goal_created", table_name="goal_proposals")
    op.drop_index("ix_goal_proposals_user_goal_status", table_name="goal_proposals")
    op.drop_table("goal_proposals")

    op.drop_index("ix_goal_milestone_deps_goal", table_name="goal_milestone_dependencies")
    op.drop_table("goal_milestone_dependencies")

    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_checks = insp.get_check_constraints("goal_milestones")
    status_ck_names = [
        ck["name"]
        for ck in existing_checks
        if ck.get("name") and "skipped" in str(ck.get("sqltext", ""))
    ]
    if bind.dialect.name == "postgresql":
        for ck_name in status_ck_names:
            op.execute(
                sa.text(f'ALTER TABLE goal_milestones DROP CONSTRAINT IF EXISTS "{ck_name}"')
            )

    with op.batch_alter_table(
        "goal_milestones",
        naming_convention={"ck": "%(constraint_name)s"},
    ) as batch_op:
        batch_op.drop_constraint("uq_goal_milestones_id_goal_user", type_="unique")
        batch_op.drop_constraint("uq_goal_milestones_id_user", type_="unique")
        batch_op.drop_constraint("goal_milestone_weight_non_negative", type_="check")
        batch_op.drop_constraint("goal_milestone_evidence_status", type_="check")
        if bind.dialect.name != "postgresql":
            for ck_name in status_ck_names:
                batch_op.drop_constraint(
                    ck_name.removeprefix("ck_goal_milestones_"), type_="check"
                )
        batch_op.create_check_constraint(
            "goal_milestone_status",
            "status IN ('pending', 'in_progress', 'completed', 'skipped')",
        )
        batch_op.drop_column("provenance_type")
        batch_op.drop_column("estimated_effort_hours")
        batch_op.drop_column("evidence_json")
        batch_op.drop_column("evidence_status")
        batch_op.drop_column("success_criteria_json")
        batch_op.drop_column("weight")
        batch_op.drop_column("parent_milestone_id")

    if bind.dialect.name == "postgresql":
        op.drop_constraint("goal_version_positive", "goals", type_="check")
    op.drop_column("goals", "version")
