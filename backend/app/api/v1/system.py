"""System & model provider status endpoints (never exposes credentials)."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import get_app_settings, get_current_user
from app.db.models import AgentRun, PlanningExecutionBatch, ReportJob, User, Workflow
from app.db.session import get_db
from app.orchestration.plan_validator import REGISTERED_MOCK_TOOLS
from app.services.audit import record_audit_event
from app.services.data_export import build_owner_data_export
from app.services.planning_execution_errors import MAX_BATCH_ITEMS, MAX_CHUNK_ITEMS
from app.services.planning_execution_prep import get_execution_budgets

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


class ExecutionPauseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paused: bool
    reason: str | None = None


class ExecutionPauseResponse(BaseModel):
    paused: bool
    reason: str | None = None
    updated_at: datetime | None = None


@router.get(
    "/execution-pause",
    response_model=ExecutionPauseResponse,
    summary="Get global execution pause state",
)
def get_execution_pause(
    user: Annotated[User, Depends(get_current_user)],
) -> ExecutionPauseResponse:
    prefs = user.preferences_json if isinstance(user.preferences_json, dict) else {}
    raw_at = prefs.get("execution_paused_at")
    parsed_at = datetime.fromisoformat(raw_at) if isinstance(raw_at, str) else None
    raw_reason = prefs.get("execution_pause_reason")
    return ExecutionPauseResponse(
        paused=prefs.get("execution_paused") is True,
        reason=raw_reason if isinstance(raw_reason, str) else None,
        updated_at=parsed_at,
    )


@router.post(
    "/execution-pause",
    response_model=ExecutionPauseResponse,
    summary="Pause or resume new execution batches and item dispatches",
)
def set_execution_pause(
    payload: ExecutionPauseRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ExecutionPauseResponse:
    now = datetime.now(UTC)
    prefs = dict(user.preferences_json or {})
    prefs["execution_paused"] = payload.paused
    prefs["execution_paused_at"] = now.isoformat()
    if payload.paused:
        prefs["execution_pause_reason"] = (
            payload.reason.strip() if payload.reason and payload.reason.strip() else None
        )
    else:
        prefs.pop("execution_pause_reason", None)
    user.preferences_json = prefs
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="system.execution_paused" if payload.paused else "system.execution_resumed",
        entity_type="user",
        entity_id=user.id,
        metadata={"paused": payload.paused, "reason": prefs.get("execution_pause_reason")},
    )
    db.commit()
    return ExecutionPauseResponse(
        paused=payload.paused,
        reason=prefs.get("execution_pause_reason"),
        updated_at=now,
    )


class ToolControlItem(BaseModel):
    tool_name: str
    enabled: bool


class ToolControlUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str
    enabled: bool


@router.get(
    "/tool-controls",
    response_model=list[ToolControlItem],
    summary="List registered tools and their owner-configured enabled state",
)
def get_tool_controls(
    user: Annotated[User, Depends(get_current_user)],
) -> list[ToolControlItem]:
    prefs = user.preferences_json if isinstance(user.preferences_json, dict) else {}
    raw_disabled = prefs.get("disabled_tools")
    disabled = (
        {t for t in raw_disabled if isinstance(t, str)}
        if isinstance(raw_disabled, list)
        else set()
    )
    return [
        ToolControlItem(tool_name=name, enabled=name not in disabled)
        for name in sorted(REGISTERED_MOCK_TOOLS)
    ]


@router.post(
    "/tool-controls",
    response_model=list[ToolControlItem],
    summary="Enable or disable a registered tool for execution",
)
def set_tool_control(
    payload: ToolControlUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[ToolControlItem]:
    if payload.tool_name not in REGISTERED_MOCK_TOOLS:
        raise HTTPException(status_code=400, detail="Unknown registered tool.")
    prefs = dict(user.preferences_json or {})
    raw_disabled = prefs.get("disabled_tools")
    disabled = (
        {t for t in raw_disabled if isinstance(t, str) and t in REGISTERED_MOCK_TOOLS}
        if isinstance(raw_disabled, list)
        else set()
    )
    if payload.enabled:
        disabled.discard(payload.tool_name)
    else:
        disabled.add(payload.tool_name)
    prefs["disabled_tools"] = sorted(disabled)
    user.preferences_json = prefs
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="system.tool_enabled" if payload.enabled else "system.tool_disabled",
        entity_type="tool",
        entity_id=payload.tool_name,
        metadata={"tool_name": payload.tool_name, "enabled": payload.enabled},
    )
    db.commit()
    return [
        ToolControlItem(tool_name=name, enabled=name not in disabled)
        for name in sorted(REGISTERED_MOCK_TOOLS)
    ]


class ExecutionBudgetsView(BaseModel):
    max_batch_items: int
    max_chunk_items: int
    daily_token_budget: int | None = None


class ExecutionBudgetsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_batch_items: int = Field(ge=1, le=MAX_BATCH_ITEMS)
    max_chunk_items: int = Field(ge=1, le=MAX_CHUNK_ITEMS)
    daily_token_budget: int | None = Field(default=None, ge=100)


@router.get(
    "/budgets",
    response_model=ExecutionBudgetsView,
    summary="Get owner-configured execution and token budgets",
)
def get_budgets(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ExecutionBudgetsView:
    batch_cap, chunk_cap, token_cap = get_execution_budgets(db, user_id=user.id)
    return ExecutionBudgetsView(
        max_batch_items=batch_cap,
        max_chunk_items=chunk_cap,
        daily_token_budget=token_cap,
    )


@router.post(
    "/budgets",
    response_model=ExecutionBudgetsView,
    summary="Update owner-configured execution and token budgets",
)
def update_budgets(
    payload: ExecutionBudgetsUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ExecutionBudgetsView:
    prefs = dict(user.preferences_json or {})
    prefs["budgets"] = {
        "max_batch_items": payload.max_batch_items,
        "max_chunk_items": payload.max_chunk_items,
        "daily_token_budget": payload.daily_token_budget,
    }
    user.preferences_json = prefs
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="system.budgets_updated",
        entity_type="user",
        entity_id=user.id,
        metadata=prefs["budgets"],
    )
    db.commit()
    return ExecutionBudgetsView(
        max_batch_items=payload.max_batch_items,
        max_chunk_items=payload.max_chunk_items,
        daily_token_budget=payload.daily_token_budget,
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
