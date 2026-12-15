"""Phase 6D.1.2: Deferrable constraint triggers for task-goal-milestone & project integrity.

Revision ID: 0013_phase6d1_2_cascade_integrity
Revises: 0012_phase6d1_1_remediation
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_phase6d1_2_cascade"
down_revision: str | Sequence[str] | None = "0012_phase6d1_1_remediation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Replace immediate triggers with DEFERRABLE INITIALLY DEFERRED constraint triggers."""
    dialect = op.get_bind().dialect.name
    if dialect != "postgresql":
        return

    # Remove immediate 0012 triggers that rejected intermediate ON DELETE SET NULL states
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_tasks_milestone_goal_match ON tasks;"))
    op.execute(
        sa.text(
            "DROP TRIGGER IF EXISTS trg_task_goal_links_milestone_integrity ON task_goal_links;"
        )
    )

    # Canonical validator using FOR SHARE locks for MVCC concurrency safety
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION validate_task_milestone_invariant(p_task_id UUID)
            RETURNS void AS $$
            DECLARE
                t_rec RECORD;
                ms_goal_id UUID;
                proj_goal_id UUID;
            BEGIN
                SELECT id, user_id, goal_id, project_id, milestone_id
                INTO t_rec
                FROM tasks
                WHERE id = p_task_id
                FOR SHARE;

                IF NOT FOUND OR t_rec.milestone_id IS NULL THEN
                    RETURN;
                END IF;

                SELECT goal_id INTO ms_goal_id
                FROM goal_milestones
                WHERE id = t_rec.milestone_id AND user_id = t_rec.user_id;

                IF ms_goal_id IS NULL THEN
                    RETURN;
                END IF;

                IF t_rec.goal_id IS NOT NULL AND t_rec.goal_id = ms_goal_id THEN
                    RETURN;
                END IF;

                IF t_rec.project_id IS NOT NULL THEN
                    SELECT goal_id INTO proj_goal_id
                    FROM projects
                    WHERE id = t_rec.project_id AND user_id = t_rec.user_id
                    FOR SHARE;
                    IF proj_goal_id IS NOT NULL AND proj_goal_id = ms_goal_id THEN
                        RETURN;
                    END IF;
                END IF;

                IF EXISTS (
                    SELECT 1 FROM task_goal_links
                    WHERE task_id = t_rec.id
                      AND user_id = t_rec.user_id
                      AND goal_id = ms_goal_id
                    FOR SHARE
                ) THEN
                    RETURN;
                END IF;

                RAISE EXCEPTION
                    'Task (%) milestone_id (%) must belong to an associated goal '
                    '(task.goal_id, project.goal_id, or task_goal_links).',
                    t_rec.id, t_rec.milestone_id
                    USING ERRCODE = '23514';
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION trg_fn_tasks_milestone_deferred()
            RETURNS trigger AS $$
            BEGIN
                PERFORM validate_task_milestone_invariant(NEW.id);
                RETURN NULL;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE CONSTRAINT TRIGGER trg_tasks_milestone_goal_match
            AFTER INSERT OR UPDATE OF milestone_id, goal_id, project_id ON tasks
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW
            EXECUTE FUNCTION trg_fn_tasks_milestone_deferred();
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION trg_fn_links_milestone_deferred()
            RETURNS trigger AS $$
            BEGIN
                IF TG_OP = 'DELETE' THEN
                    PERFORM validate_task_milestone_invariant(OLD.task_id);
                ELSE
                    PERFORM validate_task_milestone_invariant(NEW.task_id);
                    IF TG_OP = 'UPDATE' AND OLD.task_id IS DISTINCT FROM NEW.task_id THEN
                        PERFORM validate_task_milestone_invariant(OLD.task_id);
                    END IF;
                END IF;
                RETURN NULL;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE CONSTRAINT TRIGGER trg_task_goal_links_milestone_integrity
            AFTER INSERT OR UPDATE OF goal_id, task_id OR DELETE ON task_goal_links
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW
            EXECUTE FUNCTION trg_fn_links_milestone_deferred();
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION trg_fn_projects_milestone_deferred()
            RETURNS trigger AS $$
            DECLARE
                v_proj_id UUID;
                t_row RECORD;
            BEGIN
                v_proj_id := COALESCE(NEW.id, OLD.id);
                FOR t_row IN
                    SELECT id FROM tasks
                    WHERE project_id = v_proj_id AND milestone_id IS NOT NULL
                LOOP
                    PERFORM validate_task_milestone_invariant(t_row.id);
                END LOOP;
                RETURN NULL;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE CONSTRAINT TRIGGER trg_projects_goal_milestone_integrity
            AFTER UPDATE OF goal_id OR DELETE ON projects
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW
            EXECUTE FUNCTION trg_fn_projects_milestone_deferred();
            """
        )
    )


def downgrade() -> None:
    """Remove 0013 deferred triggers and restore 0012 immediate triggers."""
    dialect = op.get_bind().dialect.name
    if dialect != "postgresql":
        return

    op.execute(
        sa.text("DROP TRIGGER IF EXISTS trg_projects_goal_milestone_integrity ON projects;")
    )
    op.execute(sa.text("DROP FUNCTION IF EXISTS trg_fn_projects_milestone_deferred();"))
    op.execute(
        sa.text(
            "DROP TRIGGER IF EXISTS trg_task_goal_links_milestone_integrity ON task_goal_links;"
        )
    )
    op.execute(sa.text("DROP FUNCTION IF EXISTS trg_fn_links_milestone_deferred();"))
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_tasks_milestone_goal_match ON tasks;"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS trg_fn_tasks_milestone_deferred();"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS validate_task_milestone_invariant(UUID);"))

    # Restore 0012 immediate triggers
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_tasks_milestone_goal_match
            BEFORE INSERT OR UPDATE OF milestone_id, goal_id, project_id ON tasks
            FOR EACH ROW
            EXECUTE FUNCTION enforce_task_milestone_goal_match();
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_task_goal_links_milestone_integrity
            AFTER DELETE OR UPDATE OF goal_id, task_id ON task_goal_links
            FOR EACH ROW
            EXECUTE FUNCTION enforce_link_change_keeps_milestone_valid();
            """
        )
    )
