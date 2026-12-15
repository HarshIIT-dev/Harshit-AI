"""Phase 6D.2.1: Planning input fence, one-approved-per-scope index, and strict immutability.

Revision ID: 0015_phase6d2_1_remediation
Revises: 0014_phase6d2_lifecycle
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_phase6d2_1_remediation"
down_revision: str | Sequence[str] | None = "0014_phase6d2_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FENCE_TABLES = (
    "tasks",
    "task_goal_links",
    "goal_milestone_dependencies",
    "goals",
    "goal_milestones",
    "projects",
    "planning_capacity_settings",
)


def upgrade() -> None:
    """Add planning_input_fences, fence triggers, partial unique index, and strict immutability."""
    dialect = op.get_bind().dialect.name

    op.create_table(
        "planning_input_fences",
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("input_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.CheckConstraint("input_version >= 1", name="planning_input_fence_version_positive"),
        sa.PrimaryKeyConstraint("user_id"),
    )

    if dialect != "postgresql":
        op.create_index(
            "uq_planning_plans_one_approved_per_scope",
            "planning_plans",
            ["user_id", "horizon", "start_date", "end_date", "scope_domain", "scope_goal_id"],
            unique=True,
            sqlite_where=sa.text("status = 'APPROVED'"),
        )
        return

    # 1. One APPROVED plan per (user_id, horizon, start_date, end_date, scope_domain, scope_goal_id)
    op.execute(
        sa.text(
            """
            CREATE UNIQUE INDEX uq_planning_plans_one_approved_per_scope
            ON planning_plans (
                user_id, horizon, start_date, end_date, scope_domain, scope_goal_id
            ) NULLS NOT DISTINCT
            WHERE status = 'APPROVED';
            """
        )
    )

    # 2. Per-owner fence bump trigger on all 7 planning-input tables
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION bump_planning_input_fence()
            RETURNS trigger AS $$
            DECLARE
                v_uid UUID;
            BEGIN
                IF TG_OP IN ('INSERT', 'UPDATE') THEN
                    v_uid := NEW.user_id;
                    UPDATE planning_input_fences
                    SET input_version = input_version + 1, updated_at = now()
                    WHERE user_id = v_uid;
                    IF NOT FOUND THEN
                        INSERT INTO planning_input_fences (user_id, input_version, updated_at)
                        VALUES (v_uid, 1, now())
                        ON CONFLICT (user_id) DO UPDATE
                        SET input_version = planning_input_fences.input_version + 1,
                            updated_at = now();
                    END IF;
                END IF;

                IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND OLD.user_id IS DISTINCT FROM NEW.user_id) THEN
                    v_uid := OLD.user_id;
                    UPDATE planning_input_fences
                    SET input_version = input_version + 1, updated_at = now()
                    WHERE user_id = v_uid;
                END IF;
                RETURN NULL;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    for tbl in _FENCE_TABLES:
        op.execute(
            sa.text(
                f"""
                CREATE TRIGGER trg_{tbl}_bump_planning_fence
                AFTER INSERT OR UPDATE OR DELETE ON {tbl}
                FOR EACH ROW
                EXECUTE FUNCTION bump_planning_input_fence();
                """
            )
        )

    # 3. Remove spoofable GUC cascade context (6D2-L01) & tighten APPROVED->SUPERSEDED allowlist (6D2-L02)
    op.execute(
        sa.text("DROP TRIGGER IF EXISTS trg_planning_plan_items_immutable ON planning_plan_items;")
    )
    op.execute(sa.text("DROP FUNCTION IF EXISTS enforce_planning_plan_items_immutability();"))
    op.execute(
        sa.text("DROP TRIGGER IF EXISTS trg_planning_plans_cascade_delete_ctx ON planning_plans;")
    )
    op.execute(sa.text("DROP FUNCTION IF EXISTS mark_planning_plan_deleting();"))
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_planning_plans_immutable ON planning_plans;"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS enforce_planning_plan_immutability();"))

    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION enforce_planning_plan_immutability()
            RETURNS trigger AS $$
            BEGIN
                IF TG_OP = 'DELETE' THEN
                    IF OLD.status IN ('APPROVED', 'REJECTED', 'SUPERSEDED', 'EXPIRED', 'STALE') THEN
                        RAISE EXCEPTION 'Historical planning_plans (%) records cannot be deleted.', OLD.status
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN OLD;
                END IF;

                IF OLD.status = 'APPROVED' THEN
                    IF NEW.status = 'SUPERSEDED'
                       AND NEW.user_id = OLD.user_id
                       AND NEW.horizon = OLD.horizon
                       AND NEW.scope_domain IS NOT DISTINCT FROM OLD.scope_domain
                       AND NEW.scope_goal_id IS NOT DISTINCT FROM OLD.scope_goal_id
                       AND NEW.start_date = OLD.start_date
                       AND NEW.end_date = OLD.end_date
                       AND NEW.plan_version = OLD.plan_version
                       AND NEW.supersedes_plan_id IS NOT DISTINCT FROM OLD.supersedes_plan_id
                       AND NEW.source_state_hash = OLD.source_state_hash
                       AND NEW.scoring_model_version = OLD.scoring_model_version
                       AND NEW.capacity_snapshot_json::text = OLD.capacity_snapshot_json::text
                       AND NEW.capacity_summary_json::text = OLD.capacity_summary_json::text
                       AND NEW.cross_domain_summary_json::text = OLD.cross_domain_summary_json::text
                       AND NEW.ai_advisory_json::text IS NOT DISTINCT FROM OLD.ai_advisory_json::text
                       AND NEW.missing_information_json::text = OLD.missing_information_json::text
                       AND NEW.metadata_json::text = OLD.metadata_json::text
                       AND NEW.approval_note IS NOT DISTINCT FROM OLD.approval_note
                       AND NEW.rejection_reason IS NOT DISTINCT FROM OLD.rejection_reason
                       AND NEW.stale_reason IS NOT DISTINCT FROM OLD.stale_reason
                       AND NEW.decision_by_user_id IS NOT DISTINCT FROM OLD.decision_by_user_id
                       AND NEW.expires_at = OLD.expires_at
                       AND NEW.approved_at IS NOT DISTINCT FROM OLD.approved_at
                       AND NEW.rejected_at IS NOT DISTINCT FROM OLD.rejected_at
                       AND NEW.stale_at IS NOT DISTINCT FROM OLD.stale_at
                       AND NEW.created_at = OLD.created_at
                    THEN
                        RETURN NEW;
                    END IF;
                    RAISE EXCEPTION 'Approved planning_plans records are immutable.'
                        USING ERRCODE = '23514';
                END IF;

                IF OLD.status IN ('REJECTED', 'SUPERSEDED', 'EXPIRED', 'STALE') THEN
                    RAISE EXCEPTION 'Terminal planning_plans status (%) cannot be modified.', OLD.status
                        USING ERRCODE = '23514';
                END IF;

                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_planning_plans_immutable
            BEFORE UPDATE OR DELETE ON planning_plans
            FOR EACH ROW
            EXECUTE FUNCTION enforce_planning_plan_immutability();
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION enforce_planning_plan_items_immutability()
            RETURNS trigger AS $$
            DECLARE
                v_plan_id UUID;
                v_status VARCHAR(32);
            BEGIN
                v_plan_id := COALESCE(NEW.plan_id, OLD.plan_id);
                SELECT status INTO v_status FROM planning_plans WHERE id = v_plan_id;
                IF FOUND AND v_status IN ('APPROVED', 'REJECTED', 'SUPERSEDED', 'EXPIRED', 'STALE') THEN
                    RAISE EXCEPTION 'Items of % planning_plans records are immutable.', v_status
                        USING ERRCODE = '23514';
                END IF;
                RETURN COALESCE(NEW, OLD);
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_planning_plan_items_immutable
            BEFORE INSERT OR UPDATE OR DELETE ON planning_plan_items
            FOR EACH ROW
            EXECUTE FUNCTION enforce_planning_plan_items_immutability();
            """
        )
    )


def downgrade() -> None:
    """Restore 0014 state and remove fence infrastructure and partial unique index."""
    dialect = op.get_bind().dialect.name
    if dialect != "postgresql":
        op.drop_index("uq_planning_plans_one_approved_per_scope", table_name="planning_plans")
        op.drop_table("planning_input_fences")
        return

    op.execute(
        sa.text("DROP TRIGGER IF EXISTS trg_planning_plan_items_immutable ON planning_plan_items;")
    )
    op.execute(sa.text("DROP FUNCTION IF EXISTS enforce_planning_plan_items_immutability();"))
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_planning_plans_immutable ON planning_plans;"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS enforce_planning_plan_immutability();"))

    for tbl in _FENCE_TABLES:
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_{tbl}_bump_planning_fence ON {tbl};"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS bump_planning_input_fence();"))
    op.execute(sa.text("DROP INDEX IF EXISTS uq_planning_plans_one_approved_per_scope;"))
    op.drop_table("planning_input_fences")

    # Restore 0014 triggers
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION enforce_planning_plan_immutability()
            RETURNS trigger AS $$
            BEGIN
                IF OLD.status = 'APPROVED' THEN
                    IF NEW.status = 'SUPERSEDED'
                       AND NEW.user_id = OLD.user_id
                       AND NEW.horizon = OLD.horizon
                       AND NEW.scope_domain IS NOT DISTINCT FROM OLD.scope_domain
                       AND NEW.scope_goal_id IS NOT DISTINCT FROM OLD.scope_goal_id
                       AND NEW.start_date = OLD.start_date
                       AND NEW.end_date = OLD.end_date
                       AND NEW.plan_version = OLD.plan_version
                       AND NEW.source_state_hash = OLD.source_state_hash
                       AND NEW.scoring_model_version = OLD.scoring_model_version
                       AND NEW.capacity_snapshot_json::text = OLD.capacity_snapshot_json::text
                       AND NEW.capacity_summary_json::text = OLD.capacity_summary_json::text
                       AND NEW.cross_domain_summary_json::text = OLD.cross_domain_summary_json::text
                       AND NEW.missing_information_json::text = OLD.missing_information_json::text
                       AND NEW.approval_note IS NOT DISTINCT FROM OLD.approval_note
                       AND NEW.approved_at IS NOT DISTINCT FROM OLD.approved_at
                       AND NEW.decision_by_user_id IS NOT DISTINCT FROM OLD.decision_by_user_id
                    THEN
                        RETURN NEW;
                    END IF;
                    RAISE EXCEPTION 'Approved planning_plans records are immutable.'
                        USING ERRCODE = '23514';
                END IF;
                IF OLD.status IN ('REJECTED', 'SUPERSEDED', 'EXPIRED', 'STALE') THEN
                    RAISE EXCEPTION 'Terminal planning_plans status (%) cannot be modified.', OLD.status
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_planning_plans_immutable
            BEFORE UPDATE ON planning_plans
            FOR EACH ROW
            EXECUTE FUNCTION enforce_planning_plan_immutability();
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION mark_planning_plan_deleting()
            RETURNS trigger AS $$
            BEGIN
                PERFORM set_config('paios.deleting_plan_id', OLD.id::text, true);
                RETURN OLD;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_planning_plans_cascade_delete_ctx
            BEFORE DELETE ON planning_plans
            FOR EACH ROW
            EXECUTE FUNCTION mark_planning_plan_deleting();
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION enforce_planning_plan_items_immutability()
            RETURNS trigger AS $$
            DECLARE
                v_plan_id UUID;
                v_status VARCHAR(32);
            BEGIN
                v_plan_id := COALESCE(NEW.plan_id, OLD.plan_id);
                SELECT status INTO v_status FROM planning_plans WHERE id = v_plan_id;
                IF FOUND AND v_status IN ('APPROVED', 'REJECTED', 'SUPERSEDED', 'EXPIRED', 'STALE') THEN
                    IF TG_OP = 'DELETE'
                       AND current_setting('paios.deleting_plan_id', true) = OLD.plan_id::text
                    THEN
                        RETURN OLD;
                    END IF;
                    RAISE EXCEPTION 'Items of % planning_plans records are immutable.', v_status
                        USING ERRCODE = '23514';
                END IF;
                RETURN COALESCE(NEW, OLD);
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_planning_plan_items_immutable
            BEFORE INSERT OR UPDATE OR DELETE ON planning_plan_items
            FOR EACH ROW
            EXECUTE FUNCTION enforce_planning_plan_items_immutability();
            """
        )
    )
