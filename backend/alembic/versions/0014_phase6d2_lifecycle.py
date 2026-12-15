"""Phase 6D.2: Planning lifecycle provenance, STALE status, and historical immutability.

Revision ID: 0014_phase6d2_lifecycle
Revises: 0013_phase6d1_2_cascade
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_phase6d2_lifecycle"
down_revision: str | Sequence[str] | None = "0013_phase6d1_2_cascade"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add provenance/STALE columns and DB immutability triggers on planning_plans/items."""
    dialect = op.get_bind().dialect.name

    with op.batch_alter_table(
        "planning_plans",
        naming_convention={"ck": "%(constraint_name)s"},
    ) as batch_op:
        batch_op.add_column(
            sa.Column(
                "scoring_model_version",
                sa.String(length=32),
                nullable=False,
                server_default="6d.1.v1",
            )
        )
        batch_op.add_column(
            sa.Column(
                "capacity_snapshot_json",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'::json") if dialect == "postgresql" else sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "metadata_json",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'::json") if dialect == "postgresql" else sa.text("'{}'"),
            )
        )
        batch_op.add_column(sa.Column("stale_reason", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "decision_by_user_id",
                sa.Uuid(as_uuid=True),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            )
        )
        batch_op.add_column(sa.Column("stale_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.drop_constraint("planning_plan_status", type_="check")
        batch_op.create_check_constraint(
            "planning_plan_status",
            "status IN ('DRAFT', 'READY_FOR_REVIEW', 'APPROVED', 'REJECTED', "
            "'SUPERSEDED', 'EXPIRED', 'STALE')",
        )

    with op.batch_alter_table("planning_plan_items") as batch_op:
        batch_op.add_column(
            sa.Column(
                "task_title",
                sa.String(length=240),
                nullable=False,
                server_default="",
            )
        )

    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION enforce_planning_plan_immutability()
                RETURNS trigger AS $$
                BEGIN
                    IF OLD.status = 'APPROVED' THEN
                        -- Only allow APPROVED -> SUPERSEDED with all snapshot fields unchanged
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


def downgrade() -> None:
    """Remove Phase 6D.2 immutability triggers and provenance/STALE columns."""
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(
            sa.text("DROP TRIGGER IF EXISTS trg_planning_plan_items_immutable ON planning_plan_items;")
        )
        op.execute(sa.text("DROP FUNCTION IF EXISTS enforce_planning_plan_items_immutability();"))
        op.execute(
            sa.text(
                "DROP TRIGGER IF EXISTS trg_planning_plans_cascade_delete_ctx ON planning_plans;"
            )
        )
        op.execute(sa.text("DROP FUNCTION IF EXISTS mark_planning_plan_deleting();"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_planning_plans_immutable ON planning_plans;"))
        op.execute(sa.text("DROP FUNCTION IF EXISTS enforce_planning_plan_immutability();"))

    with op.batch_alter_table("planning_plan_items") as batch_op:
        batch_op.drop_column("task_title")

    with op.batch_alter_table(
        "planning_plans",
        naming_convention={"ck": "%(constraint_name)s"},
    ) as batch_op:
        batch_op.drop_constraint("planning_plan_status", type_="check")
        batch_op.create_check_constraint(
            "planning_plan_status",
            "status IN ('DRAFT', 'READY_FOR_REVIEW', 'APPROVED', 'REJECTED', "
            "'SUPERSEDED', 'EXPIRED')",
        )
        batch_op.drop_column("superseded_at")
        batch_op.drop_column("stale_at")
        batch_op.drop_column("decision_by_user_id")
        batch_op.drop_column("stale_reason")
        batch_op.drop_column("metadata_json")
        batch_op.drop_column("capacity_snapshot_json")
        batch_op.drop_column("scoring_model_version")
