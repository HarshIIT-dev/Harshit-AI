"""Phase 6D.1.1: Task role constraint & DB-level task-goal-milestone integrity trigger.

Revision ID: 0012_phase6d1_1_remediation
Revises: 0011_phase6d_planning
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_phase6d1_1_remediation"
down_revision: str | Sequence[str] | None = "0011_phase6d_planning"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add tasks.task_role and PostgreSQL trigger enforcing milestone-goal consistency."""
    dialect = op.get_bind().dialect.name

    with op.batch_alter_table(
        "tasks",
        naming_convention={"ck": "%(constraint_name)s"},
    ) as batch_op:
        batch_op.add_column(
            sa.Column(
                "task_role",
                sa.String(length=32),
                nullable=False,
                server_default="milestone_execution",
            )
        )
        batch_op.create_check_constraint(
            "task_role_valid",
            "task_role IN ('milestone_execution', 'preparatory')",
        )

    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION enforce_task_milestone_goal_match()
                RETURNS trigger AS $$
                DECLARE
                    ms_goal_id UUID;
                    proj_goal_id UUID;
                BEGIN
                    IF NEW.milestone_id IS NULL THEN
                        RETURN NEW;
                    END IF;

                    SELECT goal_id INTO ms_goal_id
                    FROM goal_milestones
                    WHERE id = NEW.milestone_id AND user_id = NEW.user_id;

                    IF ms_goal_id IS NULL THEN
                        RETURN NEW;
                    END IF;

                    IF NEW.goal_id IS NOT NULL AND NEW.goal_id = ms_goal_id THEN
                        RETURN NEW;
                    END IF;

                    IF NEW.project_id IS NOT NULL THEN
                        SELECT goal_id INTO proj_goal_id
                        FROM projects
                        WHERE id = NEW.project_id AND user_id = NEW.user_id;
                        IF proj_goal_id IS NOT NULL AND proj_goal_id = ms_goal_id THEN
                            RETURN NEW;
                        END IF;
                    END IF;

                    IF EXISTS (
                        SELECT 1 FROM task_goal_links
                        WHERE task_id = NEW.id
                          AND user_id = NEW.user_id
                          AND goal_id = ms_goal_id
                    ) THEN
                        RETURN NEW;
                    END IF;

                    RAISE EXCEPTION 'Task milestone_id (%) must belong to a goal associated with the task.', NEW.milestone_id
                        USING ERRCODE = '23514';
                END;
                $$ LANGUAGE plpgsql;
                """
            )
        )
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
                CREATE OR REPLACE FUNCTION enforce_link_change_keeps_milestone_valid()
                RETURNS trigger AS $$
                DECLARE
                    t_rec RECORD;
                    ms_goal_id UUID;
                    proj_goal_id UUID;
                BEGIN
                    SELECT id, user_id, goal_id, project_id, milestone_id
                    INTO t_rec
                    FROM tasks
                    WHERE id = OLD.task_id;

                    IF NOT FOUND OR t_rec.milestone_id IS NULL THEN
                        RETURN OLD;
                    END IF;

                    SELECT goal_id INTO ms_goal_id
                    FROM goal_milestones
                    WHERE id = t_rec.milestone_id AND user_id = t_rec.user_id;

                    IF ms_goal_id IS NULL THEN
                        RETURN OLD;
                    END IF;

                    IF t_rec.goal_id IS NOT NULL AND t_rec.goal_id = ms_goal_id THEN
                        RETURN OLD;
                    END IF;

                    IF t_rec.project_id IS NOT NULL THEN
                        SELECT goal_id INTO proj_goal_id
                        FROM projects
                        WHERE id = t_rec.project_id AND user_id = t_rec.user_id;
                        IF proj_goal_id IS NOT NULL AND proj_goal_id = ms_goal_id THEN
                            RETURN OLD;
                        END IF;
                    END IF;

                    IF EXISTS (
                        SELECT 1 FROM task_goal_links
                        WHERE task_id = t_rec.id
                          AND user_id = t_rec.user_id
                          AND goal_id = ms_goal_id
                    ) THEN
                        RETURN OLD;
                    END IF;

                    RAISE EXCEPTION 'Cannot remove task_goal_link because task milestone_id (%) requires that goal.', t_rec.milestone_id
                        USING ERRCODE = '23514';
                END;
                $$ LANGUAGE plpgsql;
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


def downgrade() -> None:
    """Remove PostgreSQL milestone-goal triggers and tasks.task_role."""
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(
            sa.text(
                "DROP TRIGGER IF EXISTS trg_task_goal_links_milestone_integrity "
                "ON task_goal_links;"
            )
        )
        op.execute(sa.text("DROP FUNCTION IF EXISTS enforce_link_change_keeps_milestone_valid();"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_tasks_milestone_goal_match ON tasks;"))
        op.execute(sa.text("DROP FUNCTION IF EXISTS enforce_task_milestone_goal_match();"))

    with op.batch_alter_table(
        "tasks",
        naming_convention={"ck": "%(constraint_name)s"},
    ) as batch_op:
        batch_op.drop_constraint("task_role_valid", type_="check")
        batch_op.drop_column("task_role")
