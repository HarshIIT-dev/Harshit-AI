"""Phase 5B: identity profiles, goal milestones, project context/decisions, and persistent memory tables.

Revision ID: 0006_phase5b_memory_persistence
Revises: 0005_phase4a_agent_metadata
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_phase5b_memory_persistence"
down_revision: str | Sequence[str] | None = "0005_phase4a_agent_metadata"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
UUIDType = sa.Uuid(as_uuid=True)


def upgrade() -> None:
    """Create Phase 5B identity and persistent memory tables with composite ownership FKs."""
    # Add composite (id, user_id) unique constraints on existing parent tables
    # so child tables can enforce owner matching at the database level.
    with op.batch_alter_table("goals") as batch_op:
        batch_op.create_unique_constraint("uq_goals_id_user", ["id", "user_id"])

    with op.batch_alter_table("projects") as batch_op:
        batch_op.create_unique_constraint("uq_projects_id_user", ["id", "user_id"])

    with op.batch_alter_table("workflows") as batch_op:
        batch_op.create_unique_constraint("uq_workflows_id_user", ["id", "user_id"])

    # 1. identity_profiles
    op.create_table(
        "identity_profiles",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("preferred_name", sa.String(120), nullable=True),
        sa.Column("background_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("skills_json", JSONType, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("principles_json", JSONType, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("preferences_json", JSONType, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("constraints_json", JSONType, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "reserved_decisions_json", JSONType, nullable=False, server_default=sa.text("'[]'")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("version >= 1", name="ck_identity_profiles_identity_profile_version_positive"),
        sa.UniqueConstraint("user_id", "version", name="uq_identity_profiles_user_version"),
    )
    op.create_index("ix_identity_profiles_user_active", "identity_profiles", ["user_id", "is_active"])
    op.create_index(
        "ix_identity_profiles_one_active_per_user",
        "identity_profiles",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )

    # 2. goal_milestones
    op.create_table(
        "goal_milestones",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("goal_id", UUIDType, nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("target_date", sa.Date(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["goal_id", "user_id"],
            ["goals.id", "goals.user_id"],
            ondelete="CASCADE",
            name="fk_goal_milestones_goal_user",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'in_progress', 'completed', 'skipped')",
            name="ck_goal_milestones_goal_milestone_status",
        ),
        sa.CheckConstraint(
            "position >= 0", name="ck_goal_milestones_goal_milestone_position_non_negative"
        ),
    )
    op.create_index("ix_goal_milestones_goal_position", "goal_milestones", ["goal_id", "position"])
    op.create_index("ix_goal_milestones_user", "goal_milestones", ["user_id"])

    # 3. project_contexts
    op.create_table(
        "project_contexts",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("project_id", UUIDType, nullable=False, unique=True),
        sa.Column("architecture_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "technology_stack_json", JSONType, nullable=False, server_default=sa.text("'[]'")
        ),
        sa.Column("current_status", sa.String(64), nullable=False, server_default="active"),
        sa.Column(
            "current_blockers_json", JSONType, nullable=False, server_default=sa.text("'[]'")
        ),
        sa.Column("next_actions_json", JSONType, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("context_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "user_id"],
            ["projects.id", "projects.user_id"],
            ondelete="CASCADE",
            name="fk_project_contexts_project_user",
        ),
        sa.CheckConstraint(
            "context_version >= 1", name="ck_project_contexts_project_context_version_positive"
        ),
    )
    op.create_index("ix_project_contexts_user_project", "project_contexts", ["user_id", "project_id"])

    # 4. project_decisions
    op.create_table(
        "project_decisions",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("project_id", UUIDType, nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("rationale", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "alternatives_considered_json",
            JSONType,
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column("status", sa.String(32), nullable=False, server_default="accepted"),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_ref", sa.String(255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "user_id"],
            ["projects.id", "projects.user_id"],
            ondelete="CASCADE",
            name="fk_project_decisions_project_user",
        ),
        sa.CheckConstraint(
            "status IN ('proposed', 'accepted', 'superseded', 'deprecated')",
            name="ck_project_decisions_project_decision_status",
        ),
    )
    op.create_index(
        "ix_project_decisions_project_status", "project_decisions", ["project_id", "status"]
    )
    op.create_index("ix_project_decisions_user", "project_decisions", ["user_id"])

    # 5. memory_items
    op.create_table(
        "memory_items",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("provenance_type", sa.String(32), nullable=False),
        sa.Column("source_trust", sa.String(32), nullable=False, server_default="medium"),
        sa.Column("source_ref", sa.String(255), nullable=True),
        sa.Column(
            "source_workflow_id",
            UUIDType,
            sa.ForeignKey("workflows.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "project_id",
            UUIDType,
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "goal_id",
            UUIDType,
            sa.ForeignKey("goals.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column(
            "confirmation_status", sa.String(32), nullable=False, server_default="unconfirmed"
        ),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("revision_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("last_accessed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("id", "user_id", name="uq_memory_items_id_user"),
        sa.CheckConstraint(
            "category IN ('semantic', 'episodic', 'procedural', 'project', 'goal', 'working')",
            name="ck_memory_items_memory_category",
        ),
        sa.CheckConstraint(
            "provenance_type IN ('user_stated', 'user_confirmed', 'document_derived', "
            "'workflow_derived', 'external_import', 'ai_inferred')",
            name="ck_memory_items_memory_provenance_type",
        ),
        sa.CheckConstraint(
            "source_trust IN ('high', 'medium', 'low', 'untrusted')",
            name="ck_memory_items_memory_source_trust",
        ),
        sa.CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="ck_memory_items_memory_confidence_range",
        ),
        sa.CheckConstraint(
            "confirmation_status IN ('confirmed', 'unconfirmed', 'rejected')",
            name="ck_memory_items_memory_confirmation_status",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active', 'superseded', 'archived')",
            name="ck_memory_items_memory_status",
        ),
        sa.CheckConstraint(
            "revision_number >= 1", name="ck_memory_items_memory_revision_positive"
        ),
        sa.CheckConstraint(
            "category != 'working' OR expires_at IS NOT NULL",
            name="ck_memory_items_working_memory_requires_expiration",
        ),
    )
    op.create_index(
        "ix_memory_items_user_cat_status", "memory_items", ["user_id", "category", "status"]
    )
    op.create_index("ix_memory_items_user_hash", "memory_items", ["user_id", "content_hash"])
    op.create_index("ix_memory_items_expires", "memory_items", ["expires_at"])

    # 6. memory_revisions
    op.create_table(
        "memory_revisions",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column("memory_id", UUIDType, nullable=False),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("previous_content", sa.Text(), nullable=True),
        sa.Column("updated_content", sa.Text(), nullable=False),
        sa.Column("change_source", sa.String(64), nullable=False),
        sa.Column("actor_type", sa.String(32), nullable=False, server_default="user"),
        sa.Column("source_ref", sa.String(255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_revisions_memory_user",
        ),
        sa.UniqueConstraint("memory_id", "revision_number", name="uq_memory_revisions_mem_rev"),
        sa.CheckConstraint(
            "revision_number >= 1", name="ck_memory_revisions_memory_revision_num_positive"
        ),
        sa.CheckConstraint(
            "actor_type IN ('user', 'system', 'curator')",
            name="ck_memory_revisions_memory_revision_actor_type",
        ),
    )
    op.create_index("ix_memory_revisions_user", "memory_revisions", ["user_id"])

    # 7. memory_relationships
    op.create_table(
        "memory_relationships",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_memory_id", UUIDType, nullable=False),
        sa.Column("target_memory_id", UUIDType, nullable=False),
        sa.Column("relation_type", sa.String(32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["source_memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_rel_source_user",
        ),
        sa.ForeignKeyConstraint(
            ["target_memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_rel_target_user",
        ),
        sa.CheckConstraint(
            "source_memory_id != target_memory_id",
            name="ck_memory_relationships_no_self_memory_relationship",
        ),
        sa.CheckConstraint(
            "relation_type IN ('related_to', 'derived_from', 'contradicts', "
            "'supersedes', 'belongs_to_project', 'supports_goal')",
            name="ck_memory_relationships_memory_relationship_type",
        ),
        sa.UniqueConstraint(
            "source_memory_id",
            "target_memory_id",
            "relation_type",
            name="uq_memory_rel_src_tgt_type",
        ),
    )
    op.create_index("ix_memory_rel_user", "memory_relationships", ["user_id"])

    # 8. memory_access_logs
    op.create_table(
        "memory_access_logs",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("memory_id", UUIDType, nullable=True),
        sa.Column("operation_type", sa.String(32), nullable=False),
        sa.Column("correlation_id", sa.String(64), nullable=True),
        sa.Column(
            "workflow_id",
            UUIDType,
            sa.ForeignKey("workflows.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_access_logs_memory_user",
        ),
        sa.CheckConstraint(
            "operation_type IN ('retrieval', 'creation', 'update', 'confirmation', "
            "'archive', 'deletion', 'feedback')",
            name="ck_memory_access_logs_memory_access_operation_type",
        ),
    )
    op.create_index(
        "ix_memory_access_logs_user_created", "memory_access_logs", ["user_id", "created_at"]
    )
    op.create_index("ix_memory_access_logs_memory", "memory_access_logs", ["memory_id"])

    # 9. memory_feedback
    op.create_table(
        "memory_feedback",
        sa.Column("id", UUIDType, primary_key=True),
        sa.Column(
            "user_id",
            UUIDType,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("memory_id", UUIDType, nullable=False),
        sa.Column("feedback_type", sa.String(32), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_feedback_memory_user",
        ),
        sa.CheckConstraint(
            "feedback_type IN ('correct', 'incorrect', 'outdated', 'not_useful', 'do_not_use')",
            name="ck_memory_feedback_memory_feedback_type",
        ),
    )
    op.create_index("ix_memory_feedback_memory", "memory_feedback", ["memory_id"])
    op.create_index("ix_memory_feedback_user", "memory_feedback", ["user_id"])


def downgrade() -> None:
    """Drop Phase 5B identity and memory tables and composite parent unique constraints."""
    op.drop_table("memory_feedback")
    op.drop_table("memory_access_logs")
    op.drop_table("memory_relationships")
    op.drop_table("memory_revisions")
    op.drop_table("memory_items")
    op.drop_table("project_decisions")
    op.drop_table("project_contexts")
    op.drop_table("goal_milestones")
    op.drop_table("identity_profiles")

    with op.batch_alter_table("workflows") as batch_op:
        batch_op.drop_constraint("uq_workflows_id_user", type_="unique")

    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_constraint("uq_projects_id_user", type_="unique")

    with op.batch_alter_table("goals") as batch_op:
        batch_op.drop_constraint("uq_goals_id_user", type_="unique")
