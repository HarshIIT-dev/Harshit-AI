"""Owner-scoped, secret-free JSON data export for backup and portability (Phase 5/8)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Goal,
    GoalMilestone,
    IdentityProfile,
    MemoryItem,
    PlanningPlan,
    Project,
    Task,
    User,
    Workflow,
)
from app.services.audit import record_audit_event


def _iso(dt: Any) -> str | None:
    if dt is None:
        return None
    if hasattr(dt, "isoformat"):
        return str(dt.isoformat())
    return str(dt)


def build_owner_data_export(
    db: Session, *, user: User, method: str = "api"
) -> dict[str, Any]:
    """Assemble an owner-scoped, secret-free JSON export and record an audit event."""
    identity = db.scalar(
        select(IdentityProfile).where(
            IdentityProfile.user_id == user.id,
            IdentityProfile.is_active.is_(True),
        )
    )
    goals = list(
        db.scalars(select(Goal).where(Goal.user_id == user.id).order_by(Goal.created_at)).all()
    )
    milestones = list(
        db.scalars(
            select(GoalMilestone)
            .where(GoalMilestone.user_id == user.id)
            .order_by(GoalMilestone.created_at)
        ).all()
    )
    projects = list(
        db.scalars(
            select(Project).where(Project.user_id == user.id).order_by(Project.created_at)
        ).all()
    )
    tasks = list(
        db.scalars(select(Task).where(Task.user_id == user.id).order_by(Task.created_at)).all()
    )
    memories = list(
        db.scalars(
            select(MemoryItem)
            .where(MemoryItem.user_id == user.id)
            .order_by(MemoryItem.created_at)
        ).all()
    )
    workflows = list(
        db.scalars(
            select(Workflow).where(Workflow.user_id == user.id).order_by(Workflow.created_at)
        ).all()
    )
    planning_plans = list(
        db.scalars(
            select(PlanningPlan)
            .where(PlanningPlan.user_id == user.id)
            .order_by(PlanningPlan.created_at)
        ).all()
    )

    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "exported_at": datetime.now(UTC).isoformat(),
        "owner": {
            "id": str(user.id),
            "email": user.email,
            "display_name": user.display_name,
            "role": user.role,
            "identity_principles": list(user.identity_principles_json or []),
            "preferences": dict(user.preferences_json or {}),
            "created_at": _iso(user.created_at),
        },
        "active_identity_profile": (
            {
                "id": str(identity.id),
                "version": identity.version,
                "preferred_name": identity.preferred_name,
                "principles": list(identity.principles_json or []),
                "background_summary": identity.background_summary,
                "skills": list(identity.skills_json or []),
                "preferences": dict(identity.preferences_json or {}),
                "constraints": dict(identity.constraints_json or {}),
                "created_at": _iso(identity.created_at),
            }
            if identity is not None
            else None
        ),
        "goals": [
            {
                "id": str(g.id),
                "title": g.title,
                "description": g.description,
                "category": g.category,
                "status": g.status,
                "priority": g.priority,
                "progress": g.progress,
                "target_date": _iso(g.target_date),
                "version": g.version,
                "created_at": _iso(g.created_at),
            }
            for g in goals
        ],
        "goal_milestones": [
            {
                "id": str(m.id),
                "goal_id": str(m.goal_id),
                "title": m.title,
                "status": m.status,
                "weight": m.weight,
                "target_date": _iso(m.target_date),
            }
            for m in milestones
        ],
        "projects": [
            {
                "id": str(p.id),
                "goal_id": str(p.goal_id) if p.goal_id else None,
                "name": p.name,
                "description": p.description,
                "status": p.status,
                "created_at": _iso(p.created_at),
            }
            for p in projects
        ],
        "tasks": [
            {
                "id": str(t.id),
                "goal_id": str(t.goal_id) if t.goal_id else None,
                "project_id": str(t.project_id) if t.project_id else None,
                "milestone_id": str(t.milestone_id) if t.milestone_id else None,
                "title": t.title,
                "description": t.description,
                "status": t.status,
                "priority": t.priority,
                "estimated_effort_hours": t.estimated_effort_hours,
                "due_date": _iso(t.due_date),
                "created_at": _iso(t.created_at),
            }
            for t in tasks
        ],
        "memories": [
            {
                "id": str(mem.id),
                "category": mem.category,
                "title": mem.title,
                "content": mem.content,
                "status": mem.status,
                "provenance_type": mem.provenance_type,
                "source_trust": mem.source_trust,
                "confirmation_status": mem.confirmation_status,
                "created_at": _iso(mem.created_at),
            }
            for mem in memories
        ],
        "workflows": [
            {
                "id": str(w.id),
                "goal_id": str(w.goal_id) if w.goal_id else None,
                "original_request": w.original_request,
                "state": w.state,
                "created_at": _iso(w.created_at),
            }
            for w in workflows
        ],
        "planning_plans": [
            {
                "id": str(pl.id),
                "horizon": pl.horizon,
                "scope_domain": pl.scope_domain,
                "status": pl.status,
                "plan_version": pl.plan_version,
                "start_date": _iso(pl.start_date),
                "end_date": _iso(pl.end_date),
                "created_at": _iso(pl.created_at),
            }
            for pl in planning_plans
        ],
    }

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="system.data_exported",
        entity_type="user",
        entity_id=user.id,
        metadata={
            "method": method,
            "goals": len(goals),
            "projects": len(projects),
            "tasks": len(tasks),
            "memories": len(memories),
        },
    )
    db.flush()
    return payload
