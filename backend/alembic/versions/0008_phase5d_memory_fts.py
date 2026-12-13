"""Phase 5D: PostgreSQL TSVECTOR generated column and GIN index for memory retrieval.

Revision ID: 0008_phase5d_memory_fts
Revises: 0007_phase5b_audit_hardening
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_phase5d_memory_fts"
down_revision: str | Sequence[str] | None = "0007_phase5b_audit_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add PostgreSQL generated search_vector TSVECTOR column and GIN index on memory_items."""
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                ALTER TABLE memory_items
                ADD COLUMN search_vector tsvector
                GENERATED ALWAYS AS (
                    setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
                    setweight(to_tsvector('english', coalesce(content, '')), 'B')
                ) STORED;
                """
            )
        )
        op.execute(
            sa.text(
                "CREATE INDEX ix_memory_items_search_vector "
                "ON memory_items USING GIN (search_vector);"
            )
        )


def downgrade() -> None:
    """Drop PostgreSQL GIN index and search_vector column from memory_items."""
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(sa.text("DROP INDEX IF EXISTS ix_memory_items_search_vector;"))
        op.execute(sa.text("ALTER TABLE memory_items DROP COLUMN IF EXISTS search_vector;"))
