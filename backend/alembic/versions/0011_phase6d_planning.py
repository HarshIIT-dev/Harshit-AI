"""Phase 6D.1: Planning foundation schema, task_goal_links, capacity settings, and plans.

Revision ID: 0011_phase6d_planning
Revises: 0010_phase6b1_audit_remediation
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_phase6d_planning"
down_revision: str | Sequence[str] | None = "0010_phase6b1_audit_remediation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add Phase 6D planning columns and tables with composite owner FKs."""
    dialect = op.get_bind().dialect.name

    with op.batch_alter_table(
        "tasks",
        naming_convention={
            "ck": "%(constraint_name)s",
            "fk": "%(constraint_name)s",
            "uq": "%(constraint_name)s",
        },
    ) as batch_op:
        batch_op.add_column(sa.Column("milestone_id", sa.Uuid(as_uuid=True), nullable=True))
        batch_op.add_column(sa.Column("estimated_effort_hours", sa.Float(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "is_hard_deadline",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false") if dialect == "postgresql" else sa.text("0"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "parallel_prep_allowed",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false") if dialect == "postgresql" else sa.text("0"),
            )
        )
        batch_op.create_unique_constraint("uq_tasks_id_user", ["id", "user_id"])
        batch_op.create_check_constraint(
            "task_effort_positive_bounded",
            "estimated_effort_hours IS NULL OR "
            "(estimated_effort_hours > 0.0 AND estimated_effort_hours <= 500.0)",
        )
        batch_op.create_index("ix_tasks_milestone", ["milestone_id"])
        if dialect != "postgresql":
            batch_op.create_foreign_key(
                "fk_tasks_milestone_user",
                "goal_milestones",
                ["milestone_id", "user_id"],
                ["id", "user_id"],
            )

    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                ALTER TABLE tasks
                ADD CONSTRAINT fk_tasks_milestone_user
                FOREIGN KEY (milestone_id, user_id)
                REFERENCES goal_milestones(id, user_id)
                ON DELETE SET NULL (milestone_id);
                """
            )
        )

    op.create_table(
        "task_goal_links",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("task_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("goal_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "contribution_weight", sa.Float(), nullable=False, server_default=sa.text("1.0")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["task_id", "user_id"],
            ["tasks.id", "tasks.user_id"],
            ondelete="CASCADE",
            name="fk_task_goal_links_task_user",
        ),
        sa.ForeignKeyConstraint(
            ["goal_id", "user_id"],
            ["goals.id", "goals.user_id"],
            ondelete="CASCADE",
            name="fk_task_goal_links_goal_user",
        ),
        sa.UniqueConstraint("task_id", "goal_id", name="uq_task_goal_links_pair"),
        sa.CheckConstraint(
            "contribution_weight > 0.0 AND contribution_weight <= 1.0",
            name="task_goal_link_weight_range",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_task_goal_links_user_goal", "task_goal_links", ["user_id", "goal_id"])

    op.create_table(
        "planning_capacity_settings",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="UTC"),
        sa.Column("weekday_capacity_hours", sa.Float(), nullable=True),
        sa.Column("weekend_capacity_hours", sa.Float(), nullable=True),
        sa.Column("weekly_capacity_hours", sa.Float(), nullable=True),
        sa.Column("buffer_ratio", sa.Float(), nullable=False, server_default=sa.text("0.15")),
        sa.Column(
            "max_domain_share_ratio", sa.Float(), nullable=False, server_default=sa.text("0.60")
        ),
        sa.Column("existing_commitments_hours_per_day", sa.JSON(), nullable=False),
        sa.Column("day_off_dates_json", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id"),
        sa.CheckConstraint(
            "weekday_capacity_hours IS NULL OR "
            "(weekday_capacity_hours >= 0.0 AND weekday_capacity_hours <= 16.0)",
            name="planning_weekday_cap_range",
        ),
        sa.CheckConstraint(
            "weekend_capacity_hours IS NULL OR "
            "(weekend_capacity_hours >= 0.0 AND weekend_capacity_hours <= 16.0)",
            name="planning_weekend_cap_range",
        ),
        sa.CheckConstraint(
            "weekly_capacity_hours IS NULL OR "
            "(weekly_capacity_hours >= 0.0 AND weekly_capacity_hours <= 112.0)",
            name="planning_weekly_cap_range",
        ),
        sa.CheckConstraint(
            "buffer_ratio >= 0.0 AND buffer_ratio <= 0.5",
            name="planning_buffer_ratio_range",
        ),
        sa.CheckConstraint(
            "max_domain_share_ratio >= 0.25 AND max_domain_share_ratio <= 1.0",
            name="planning_domain_share_range",
        ),
        sa.CheckConstraint("version >= 1", name="planning_capacity_version_positive"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "planning_plans",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("horizon", sa.String(length=32), nullable=False),
        sa.Column("scope_domain", sa.String(length=32), nullable=True),
        sa.Column("scope_goal_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="DRAFT"),
        sa.Column("plan_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("supersedes_plan_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("source_state_hash", sa.String(length=64), nullable=False),
        sa.Column("capacity_summary_json", sa.JSON(), nullable=False),
        sa.Column("cross_domain_summary_json", sa.JSON(), nullable=False),
        sa.Column("ai_advisory_json", sa.JSON(), nullable=True),
        sa.Column("missing_information_json", sa.JSON(), nullable=False),
        sa.Column("approval_note", sa.Text(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["supersedes_plan_id"], ["planning_plans.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("id", "user_id", name="uq_planning_plans_id_user"),
        sa.CheckConstraint(
            "horizon IN ('daily', 'weekly', 'goal', 'domain', 'cross_domain')",
            name="planning_plan_horizon",
        ),
        sa.CheckConstraint(
            "scope_domain IS NULL OR scope_domain IN ('career', 'learning', 'projects', 'personal')",
            name="planning_plan_scope_domain",
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'READY_FOR_REVIEW', 'APPROVED', 'REJECTED', "
            "'SUPERSEDED', 'EXPIRED')",
            name="planning_plan_status",
        ),
        sa.CheckConstraint("end_date >= start_date", name="planning_plan_date_order"),
        sa.CheckConstraint("plan_version >= 1", name="planning_plan_version_positive"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_planning_plans_user_horizon_status",
        "planning_plans",
        ["user_id", "horizon", "status"],
    )
    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                ALTER TABLE planning_plans
                ADD CONSTRAINT fk_planning_plans_scope_goal_user
                FOREIGN KEY (scope_goal_id, user_id)
                REFERENCES goals(id, user_id)
                ON DELETE SET NULL (scope_goal_id);
                """
            )
        )

    op.create_table(
        "planning_plan_items",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("plan_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("task_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("milestone_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("goal_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("domain", sa.String(length=32), nullable=False),
        sa.Column("scheduled_date", sa.Date(), nullable=True),
        sa.Column("bucket", sa.String(length=32), nullable=False),
        sa.Column("rank_position", sa.Integer(), nullable=False),
        sa.Column("priority_score", sa.Float(), nullable=False),
        sa.Column("estimated_hours", sa.Float(), nullable=True),
        sa.Column(
            "is_user_pinned",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false") if dialect == "postgresql" else sa.text("0"),
        ),
        sa.Column("score_breakdown_json", sa.JSON(), nullable=False),
        sa.Column("explanation_json", sa.JSON(), nullable=False),
        sa.Column("blocker_reasons_json", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["plan_id", "user_id"],
            ["planning_plans.id", "planning_plans.user_id"],
            ondelete="CASCADE",
            name="fk_planning_items_plan_user",
        ),
        sa.CheckConstraint(
            "domain IN ('career', 'learning', 'projects', 'personal', 'unclassified')",
            name="planning_item_domain",
        ),
        sa.CheckConstraint(
            "bucket IN ('must_do', 'should_do', 'optional', 'deferred', 'blocked')",
            name="planning_item_bucket",
        ),
        sa.CheckConstraint("rank_position >= 1", name="planning_item_rank_positive"),
        sa.CheckConstraint(
            "priority_score >= 0.0 AND priority_score <= 100.0",
            name="planning_item_score_range",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_planning_items_plan_rank", "planning_plan_items", ["plan_id", "rank_position"]
    )
    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                ALTER TABLE planning_plan_items
                ADD CONSTRAINT fk_planning_items_task_user
                FOREIGN KEY (task_id, user_id)
                REFERENCES tasks(id, user_id)
                ON DELETE SET NULL (task_id);
                """
            )
        )
        op.execute(
            sa.text(
                """
                ALTER TABLE planning_plan_items
                ADD CONSTRAINT fk_planning_items_milestone_user
                FOREIGN KEY (milestone_id, user_id)
                REFERENCES goal_milestones(id, user_id)
                ON DELETE SET NULL (milestone_id);
                """
            )
        )


def downgrade() -> None:
    """Remove Phase 6D tables and task planning columns cleanly."""
    op.drop_index("ix_planning_items_plan_rank", table_name="planning_plan_items")
    op.drop_table("planning_plan_items")

    op.drop_index("ix_planning_plans_user_horizon_status", table_name="planning_plans")
    op.drop_table("planning_plans")

    op.drop_table("planning_capacity_settings")

    op.drop_index("ix_task_goal_links_user_goal", table_name="task_goal_links")
    op.drop_table("task_goal_links")

    with op.batch_alter_table(
        "tasks",
        naming_convention={
            "ck": "%(constraint_name)s",
            "fk": "%(constraint_name)s",
            "uq": "%(constraint_name)s",
        },
    ) as batch_op:
        batch_op.drop_constraint("fk_tasks_milestone_user", type_="foreignkey")
        batch_op.drop_index("ix_tasks_milestone")
        batch_op.drop_constraint("task_effort_positive_bounded", type_="check")
        batch_op.drop_constraint("uq_tasks_id_user", type_="unique")
        batch_op.drop_column("parallel_prep_allowed")
        batch_op.drop_column("is_hard_deadline")
        batch_op.drop_column("estimated_effort_hours")
        batch_op.drop_column("milestone_id")
