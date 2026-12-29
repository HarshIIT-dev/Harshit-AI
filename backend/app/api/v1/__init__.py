"""Versioned v1 API router registration."""

from fastapi import APIRouter

from app.api.v1.activity import router as activity_router
from app.api.v1.auth import router as auth_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.domains import router as domains_router
from app.api.v1.goals import router as goals_router
from app.api.v1.identity import router as identity_router
from app.api.v1.memories import router as memories_router
from app.api.v1.personal_context import router as personal_context_router
from app.api.v1.planning import router as planning_router
from app.api.v1.planning_execution import router as planning_execution_router
from app.api.v1.projects import router as projects_router
from app.api.v1.report_jobs import router as report_jobs_router
from app.api.v1.system import router as system_router
from app.api.v1.tasks import router as tasks_router
from app.api.v1.workflows import router as workflows_router

v1_router = APIRouter(prefix="/api/v1")
v1_router.include_router(auth_router)
v1_router.include_router(goals_router)
v1_router.include_router(projects_router)
v1_router.include_router(tasks_router)
v1_router.include_router(dashboard_router)
v1_router.include_router(activity_router)
v1_router.include_router(workflows_router)
v1_router.include_router(system_router)
v1_router.include_router(memories_router)
v1_router.include_router(identity_router)
v1_router.include_router(personal_context_router)
v1_router.include_router(domains_router)
v1_router.include_router(planning_router)
v1_router.include_router(planning_execution_router)
v1_router.include_router(report_jobs_router)
