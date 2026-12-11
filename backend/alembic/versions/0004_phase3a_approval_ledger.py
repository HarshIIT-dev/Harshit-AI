"""Phase 3A: approval lifecycle fields and execution ledger attempt tracking.

Revision ID: 0004_phase3a_approval_ledger
Revises: 0003_phase2_1_hardening
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_phase3a_approval_ledger"
down_revision: str | Sequence[str] | None = "0003_phase2_1_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Extend execution_records and approval_requests for Phase 3A."""
    with op.batch_alter_table("execution_records") as batch_op:
        batch_op.add_column(sa.Column("plan_id", sa.Uuid(as_uuid=True), nullable=True))
        batch_op.add_column(
            sa.Column("attempt_number", sa.Integer(), nullable=False, server_default="1")
        )
        batch_op.add_column(
            sa.Column(
                "input_payload_hash", sa.String(length=64), nullable=False, server_default=""
            )
        )
        batch_op.add_column(
            sa.Column("verification_status", sa.String(length=32), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_execution_records_plan_id_plans",
            "plans",
            ["plan_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.drop_constraint("uq_execution_records_plan_step_id", type_="unique")
        batch_op.create_index(
            "ix_execution_records_plan_step_id", ["plan_step_id"], unique=False
        )
        batch_op.create_unique_constraint(
            "uq_execution_records_step_attempt", ["plan_step_id", "attempt_number"]
        )
        batch_op.create_check_constraint(
            "execution_record_verification_status",
            "verification_status IS NULL OR verification_status IN ('passed', 'failed')",
        )

    with op.batch_alter_table("approval_requests") as batch_op:
        batch_op.add_column(sa.Column("plan_id", sa.Uuid(as_uuid=True), nullable=True))
        batch_op.add_column(
            sa.Column(
                "action_payload_json",
                JSONType,
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(sa.Column("decision", sa.String(length=32), nullable=True))
        batch_op.add_column(
            sa.Column("decided_by_user_id", sa.Uuid(as_uuid=True), nullable=True)
        )
        batch_op.add_column(sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_foreign_key(
            "fk_approval_requests_plan_id_plans",
            "plans",
            ["plan_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_foreign_key(
            "fk_approval_requests_decided_by_user_id_users",
            "users",
            ["decided_by_user_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.drop_constraint("approval_request_status", type_="check")
        batch_op.create_check_constraint(
            "approval_request_status",
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED', 'REVOKED', 'CONSUMED')",
        )


def downgrade() -> None:
    """Revert Phase 3A extensions."""
    with op.batch_alter_table("approval_requests") as batch_op:
        batch_op.drop_constraint("approval_request_status", type_="check")
        batch_op.create_check_constraint(
            "approval_request_status",
            "status IN ('pending', 'approved', 'rejected', 'expired')",
        )
        batch_op.drop_constraint("fk_approval_requests_decided_by_user_id_users", type_="foreignkey")
        batch_op.drop_constraint("fk_approval_requests_plan_id_plans", type_="foreignkey")
        batch_op.drop_column("consumed_at")
        batch_op.drop_column("revoked_at")
        batch_op.drop_column("decided_by_user_id")
        batch_op.drop_column("decision")
        batch_op.drop_column("action_payload_json")
        batch_op.drop_column("plan_id")

    with op.batch_alter_table("execution_records") as batch_op:
        batch_op.drop_constraint("execution_record_verification_status", type_="check")
        batch_op.drop_constraint("uq_execution_records_step_attempt", type_="unique")
        batch_op.drop_index("ix_execution_records_plan_step_id")
        batch_op.create_unique_constraint("uq_execution_records_plan_step_id", ["plan_step_id"])
        batch_op.drop_constraint("fk_execution_records_plan_id_plans", type_="foreignkey")
        batch_op.drop_column("verification_status")
        batch_op.drop_column("input_payload_hash")
        batch_op.drop_column("attempt_number")
        batch_op.drop_column("plan_id")
