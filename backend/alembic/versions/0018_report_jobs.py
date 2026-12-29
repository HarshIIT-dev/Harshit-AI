"""Add persistent local report jobs.

Revision ID: 0018_report_jobs
Revises: 0017_phase6d3_execution
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0018_report_jobs"
down_revision: str | Sequence[str] | None = "0017_phase6d3_execution"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "report_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("snapshot_json", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
        sa.Column("filename", sa.String(128)),
        sa.Column("markdown", sa.Text()),
        sa.Column("error_message", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("kind IN ('planning', 'execution')", name="report_job_kind"),
        sa.CheckConstraint("status IN ('QUEUED', 'COMPLETED', 'FAILED')", name="report_job_status"),
    )
    op.create_index("ix_report_jobs_status_created", "report_jobs", ["status", "created_at"])
    op.create_index("ix_report_jobs_user_created", "report_jobs", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_report_jobs_user_created", table_name="report_jobs")
    op.drop_index("ix_report_jobs_status_created", table_name="report_jobs")
    op.drop_table("report_jobs")
