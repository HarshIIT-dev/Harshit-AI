"""System & model provider status endpoints (never exposes credentials)."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import get_app_settings, get_current_user
from app.db.models import AgentRun, PlanningExecutionBatch, ReportJob, User, Workflow
from app.db.session import get_db
from app.services.audit import record_audit_event
from app.services.data_export import build_owner_data_export

router = APIRouter(prefix="/system", tags=["system"])


class ProviderStatusResponse(BaseModel):
    """Non-sensitive model provider configuration and last connection-test status."""

    provider: str
    model: str
    configured: bool
    last_test_ok: bool | None = None
    last_test_message: str | None = None
    last_tested_at: datetime | None = None


def _build_status(request: Request, settings: Settings) -> ProviderStatusResponse:
    provider_name = settings.paios_model_provider
    if provider_name == "gemini":
        has_key = bool(
            settings.gemini_api_key is not None
            and settings.gemini_api_key.get_secret_value().strip()
        )
        model_name = settings.gemini_model
        configured = has_key and bool(model_name.strip())
    else:
        model_name = "paios-deterministic-mock-v1"
        configured = True

    last_test: dict[str, Any] | None = getattr(request.app.state, "provider_test_status", None)
    return ProviderStatusResponse(
        provider=provider_name,
        model=model_name,
        configured=configured,
        last_test_ok=last_test.get("ok") if last_test else None,
        last_test_message=last_test.get("message") if last_test else None,
        last_tested_at=last_test.get("tested_at") if last_test else None,
    )


@router.get(
    "/provider",
    response_model=ProviderStatusResponse,
    summary="Get configured model provider status",
)
def get_provider_status(
    request: Request,
    _user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ProviderStatusResponse:
    """Return configured provider and model metadata without exposing secrets."""
    return _build_status(request, settings)


class SystemUsageResponse(BaseModel):
    """Owner-scoped AI token, latency, execution batch, and report job observability."""

    total_agent_runs: int
    completed_agent_runs: int
    failed_agent_runs: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_tokens: int
    avg_latency_ms: float | None
    runs_by_provider: dict[str, int]
    execution_batches_total: int
    execution_batches_succeeded: int
    report_jobs_queued: int
    report_jobs_completed: int
    report_jobs_failed: int


@router.get(
    "/usage",
    response_model=SystemUsageResponse,
    summary="Get owner-scoped AI usage and observability summary",
)
def get_system_usage(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> SystemUsageResponse:
    """Aggregate owner-scoped AgentRun tokens/latency, execution batches, and report jobs."""
    runs = list(
        db.scalars(
            select(AgentRun)
            .join(Workflow, Workflow.id == AgentRun.workflow_id)
            .where(Workflow.user_id == user.id)
        ).all()
    )
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    latencies: list[float] = []
    runs_by_provider: dict[str, int] = {}
    completed_runs = 0
    failed_runs = 0

    for run in runs:
        if run.status == "completed":
            completed_runs += 1
        elif run.status in ("failed", "timed_out"):
            failed_runs += 1
        runs_by_provider[run.model_provider] = runs_by_provider.get(run.model_provider, 0) + 1
        usage = run.token_usage_json if isinstance(run.token_usage_json, dict) else {}
        p_tok = usage.get("prompt_tokens")
        c_tok = usage.get("completion_tokens")
        t_tok = usage.get("total_tokens")
        if isinstance(p_tok, int) and p_tok >= 0:
            prompt_tokens += p_tok
        if isinstance(c_tok, int) and c_tok >= 0:
            completion_tokens += c_tok
        if isinstance(t_tok, int) and t_tok >= 0:
            total_tokens += t_tok
        elif isinstance(p_tok, int) and isinstance(c_tok, int):
            total_tokens += max(p_tok, 0) + max(c_tok, 0)
        meta = run.metadata_json if isinstance(run.metadata_json, dict) else {}
        lat = meta.get("latency_ms")
        if isinstance(lat, (int, float)) and lat >= 0:
            latencies.append(float(lat))

    batches: list[str] = []
    if db.bind is not None and sa_inspect(db.bind).has_table("planning_execution_batches"):
        batches = list(
            db.scalars(
                select(PlanningExecutionBatch.status).where(
                    PlanningExecutionBatch.user_id == user.id
                )
            ).all()
        )
    job_statuses: list[str] = []
    if db.bind is not None and sa_inspect(db.bind).has_table("report_jobs"):
        job_statuses = list(
            db.scalars(select(ReportJob.status).where(ReportJob.user_id == user.id)).all()
        )
    return SystemUsageResponse(
        total_agent_runs=len(runs),
        completed_agent_runs=completed_runs,
        failed_agent_runs=failed_runs,
        total_prompt_tokens=prompt_tokens,
        total_completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        avg_latency_ms=round(sum(latencies) / len(latencies), 2) if latencies else None,
        runs_by_provider=runs_by_provider,
        execution_batches_total=len(batches),
        execution_batches_succeeded=sum(1 for s in batches if s == "SUCCEEDED"),
        report_jobs_queued=sum(1 for s in job_statuses if s == "QUEUED"),
        report_jobs_completed=sum(1 for s in job_statuses if s == "COMPLETED"),
        report_jobs_failed=sum(1 for s in job_statuses if s == "FAILED"),
    )


@router.get(
    "/export",
    summary="Export owner-scoped data as secret-free JSON",
)
def export_owner_data(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    """Return an owner-scoped, secret-free JSON export of user data."""
    return build_owner_data_export(db, user=user, method="api")


@router.post(
    "/provider/test",
    response_model=ProviderStatusResponse,
    summary="Run explicit model provider connection test",
)
def test_provider_connection(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ProviderStatusResponse:
    """Explicitly test configured provider connectivity without creating a workflow."""
    provider = getattr(request.app.state, "model_provider", None)
    if settings.paios_model_provider == "mock":
        ok = True
        message = "Deterministic mock provider is active (no external API call)."
    elif provider is not None and hasattr(provider, "test_connection"):
        ok, message = provider.test_connection()
    else:
        ok = False
        message = "Configured provider does not support connection testing."

    tested_at = datetime.now(UTC)
    request.app.state.provider_test_status = {
        "ok": ok,
        "message": message,
        "tested_at": tested_at,
    }
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="system.provider_tested",
        entity_type="model_provider",
        entity_id=settings.paios_model_provider,
        metadata={"ok": ok},
    )
    return _build_status(request, settings)
