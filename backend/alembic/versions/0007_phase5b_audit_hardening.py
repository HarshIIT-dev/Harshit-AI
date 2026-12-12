"""Phase 5B audit hardening: DB-level revision immutability triggers and memory_items owner FKs.

Revision ID: 0007_phase5b_audit_hardening
Revises: 0006_phase5b_memory_persistence
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_phase5b_audit_hardening"
down_revision: str | Sequence[str] | None = "0006_phase5b_memory_persistence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Enforce DB-level MemoryRevision immutability and cross-user link protection."""
    dialect = op.get_bind().dialect.name

    if dialect == "postgresql":
        # 1. PostgreSQL trigger preventing any UPDATE (bulk or direct SQL) on memory_revisions
        op.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION prevent_memory_revision_update()
                RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'memory_revisions records are immutable and cannot be updated';
                END;
                $$ LANGUAGE plpgsql;
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER trg_memory_revisions_immutable
                BEFORE UPDATE ON memory_revisions
                FOR EACH ROW
                EXECUTE FUNCTION prevent_memory_revision_update();
                """
            )
        )

        # 2. PostgreSQL 15+ column-specific ON DELETE SET NULL composite FKs on memory_items
        op.execute(
            sa.text(
                """
                ALTER TABLE memory_items
                ADD CONSTRAINT fk_memory_items_project_user
                FOREIGN KEY (project_id, user_id)
                REFERENCES projects(id, user_id)
                ON DELETE SET NULL (project_id);
                """
            )
        )
        op.execute(
            sa.text(
                """
                ALTER TABLE memory_items
                ADD CONSTRAINT fk_memory_items_goal_user
                FOREIGN KEY (goal_id, user_id)
                REFERENCES goals(id, user_id)
                ON DELETE SET NULL (goal_id);
                """
            )
        )
        op.execute(
            sa.text(
                """
                ALTER TABLE memory_items
                ADD CONSTRAINT fk_memory_items_workflow_user
                FOREIGN KEY (source_workflow_id, user_id)
                REFERENCES workflows(id, user_id)
                ON DELETE SET NULL (source_workflow_id);
                """
            )
        )
    elif dialect == "sqlite":
        # SQLite equivalents for isolated unit test verification
        op.execute(
            sa.text(
                """
                CREATE TRIGGER trg_memory_revisions_immutable
                BEFORE UPDATE ON memory_revisions
                BEGIN
                    SELECT RAISE(ABORT, 'memory_revisions records are immutable and cannot be updated');
                END;
                """
            )
        )
        for op_name in ("INSERT", "UPDATE"):
            op.execute(
                sa.text(
                    f"""
                    CREATE TRIGGER trg_memory_items_owner_links_{op_name.lower()}
                    BEFORE {op_name} ON memory_items
                    BEGIN
                        SELECT CASE
                            WHEN NEW.project_id IS NOT NULL AND NOT EXISTS (
                                SELECT 1 FROM projects WHERE id = NEW.project_id AND user_id = NEW.user_id
                            ) THEN RAISE(ABORT, 'Cross-user project_id reference is forbidden')
                            WHEN NEW.goal_id IS NOT NULL AND NOT EXISTS (
                                SELECT 1 FROM goals WHERE id = NEW.goal_id AND user_id = NEW.user_id
                            ) THEN RAISE(ABORT, 'Cross-user goal_id reference is forbidden')
                            WHEN NEW.source_workflow_id IS NOT NULL AND NOT EXISTS (
                                SELECT 1 FROM workflows WHERE id = NEW.source_workflow_id AND user_id = NEW.user_id
                            ) THEN RAISE(ABORT, 'Cross-user source_workflow_id reference is forbidden')
                        END;
                    END;
                    """
                )
            )


def downgrade() -> None:
    """Remove Phase 5B audit hardening triggers and composite FKs."""
    dialect = op.get_bind().dialect.name

    if dialect == "postgresql":
        op.execute(
            sa.text("ALTER TABLE memory_items DROP CONSTRAINT IF EXISTS fk_memory_items_workflow_user;")
        )
        op.execute(
            sa.text("ALTER TABLE memory_items DROP CONSTRAINT IF EXISTS fk_memory_items_goal_user;")
        )
        op.execute(
            sa.text("ALTER TABLE memory_items DROP CONSTRAINT IF EXISTS fk_memory_items_project_user;")
        )
        op.execute(
            sa.text("DROP TRIGGER IF EXISTS trg_memory_revisions_immutable ON memory_revisions;")
        )
        op.execute(sa.text("DROP FUNCTION IF EXISTS prevent_memory_revision_update();"))
    elif dialect == "sqlite":
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_memory_items_owner_links_update;"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_memory_items_owner_links_insert;"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_memory_revisions_immutable;"))
