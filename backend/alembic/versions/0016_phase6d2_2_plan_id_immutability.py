"""Phase 6D.2.2: Enforce planning_plans.id immutability during APPROVED->SUPERSEDED.

Revision ID: 0016_phase6d2_2_id_immutability
Revises: 0015_phase6d2_1_remediation
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_phase6d2_2_id_immutability"
down_revision: str | Sequence[str] | None = "0015_phase6d2_1_remediation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IMMUTABILITY_FN_HEADER = """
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
"""

_IMMUTABILITY_FN_COMMON_FIELDS = """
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


def upgrade() -> None:
    """Include NEW.id = OLD.id in enforce_planning_plan_immutability()."""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        sa.text(
            _IMMUTABILITY_FN_HEADER
            + "           AND NEW.id = OLD.id\n"
            + _IMMUTABILITY_FN_COMMON_FIELDS
        )
    )


def downgrade() -> None:
    """Restore Phase 6D.2.1 enforce_planning_plan_immutability() definition."""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(sa.text(_IMMUTABILITY_FN_HEADER + _IMMUTABILITY_FN_COMMON_FIELDS))
