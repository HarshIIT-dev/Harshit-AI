"""SQLAlchemy 2.x ORM models for PAIOS Phase 1."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONType


class User(Base):
    """Single-user owner account and explicit identity profile."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="owner")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    identity_principles_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    preferences_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    sessions: Mapped[list["UserSession"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    goals: Mapped[list["Goal"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    projects: Mapped[list["Project"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    tasks: Mapped[list["Task"]] = relationship(back_populates="user", cascade="all, delete-orphan")

    __table_args__ = (CheckConstraint("status IN ('active', 'disabled')", name="user_status"),)


class ReportJob(Base):
    """A locally rendered report from a captured planning or execution snapshot."""

    __tablename__ = "report_jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="QUEUED")
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    filename: Mapped[str | None] = mapped_column(String(128), nullable=True)
    markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("kind IN ('planning', 'execution')", name="report_job_kind"),
        CheckConstraint("status IN ('QUEUED', 'COMPLETED', 'FAILED')", name="report_job_status"),
        Index("ix_report_jobs_status_created", "status", "created_at"),
        Index("ix_report_jobs_user_created", "user_id", "created_at"),
    )


class UserSession(Base):
    """Server-side authenticated user session persisted in database."""

    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_token_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    csrf_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship(back_populates="sessions")


class Goal(Base):
    """Personal or professional goal owned by the user."""

    __tablename__ = "goals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="personal")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    priority: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    user: Mapped["User"] = relationship(back_populates="goals")
    projects: Mapped[list["Project"]] = relationship(back_populates="goal")
    tasks: Mapped[list["Task"]] = relationship(back_populates="goal")

    __table_args__ = (
        CheckConstraint("progress >= 0 AND progress <= 100", name="goal_progress_range"),
        CheckConstraint("version >= 1", name="goal_version_positive"),
        CheckConstraint(
            "status IN ('active', 'paused', 'completed', 'archived')",
            name="goal_status",
        ),
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'critical')",
            name="goal_priority",
        ),
        UniqueConstraint("id", "user_id", name="uq_goals_id_user"),
        Index("ix_goals_user_status", "user_id", "status"),
    )


class Project(Base):
    """Project organizing related tasks and optionally linked to a goal."""

    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("goals.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    priority: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    user: Mapped["User"] = relationship(back_populates="projects")
    goal: Mapped["Goal | None"] = relationship(back_populates="projects")
    tasks: Mapped[list["Task"]] = relationship(back_populates="project")

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'paused', 'completed', 'archived')",
            name="project_status",
        ),
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'critical')",
            name="project_priority",
        ),
        UniqueConstraint("id", "user_id", name="uq_projects_id_user"),
        Index("ix_projects_user_status", "user_id", "status"),
    )


class Task(Base):
    """Actionable task optionally linked to a project and/or goal."""

    __tablename__ = "tasks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    goal_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("goals.id", ondelete="SET NULL"), nullable=True
    )
    milestone_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    priority: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    estimated_effort_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_hard_deadline: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    parallel_prep_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    task_role: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="milestone_execution",
        server_default="milestone_execution",
    )
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    user: Mapped["User"] = relationship(back_populates="tasks")
    project: Mapped["Project | None"] = relationship(back_populates="tasks")
    goal: Mapped["Goal | None"] = relationship(back_populates="tasks")
    goal_links: Mapped[list["TaskGoalLink"]] = relationship(
        back_populates="task", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_tasks_id_user"),
        ForeignKeyConstraint(
            ["milestone_id", "user_id"],
            ["goal_milestones.id", "goal_milestones.user_id"],
            name="fk_tasks_milestone_user",
        ),
        CheckConstraint(
            "status IN ('pending', 'in_progress', 'completed', 'cancelled')",
            name="task_status",
        ),
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'critical')",
            name="task_priority",
        ),
        CheckConstraint(
            "estimated_effort_hours IS NULL OR "
            "(estimated_effort_hours > 0.0 AND estimated_effort_hours <= 500.0)",
            name="task_effort_positive_bounded",
        ),
        CheckConstraint(
            "task_role IN ('milestone_execution', 'preparatory')",
            name="task_role_valid",
        ),
        Index("ix_tasks_user_status_due", "user_id", "status", "due_date"),
        Index("ix_tasks_milestone", "milestone_id"),
    )


class AuditEvent(Base):
    """Append-only audit trail for security and operational actions."""

    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )

    __table_args__ = (
        Index("ix_audit_events_actor_created", "actor_id", "created_at"),
        Index("ix_audit_events_entity", "entity_type", "entity_id"),
    )


class Workflow(Base):
    """Persistent state-machine-governed orchestration workflow."""

    __tablename__ = "workflows"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("goals.id", ondelete="SET NULL"), nullable=True
    )
    original_request: Mapped[str] = mapped_column(Text, nullable=False)
    intent_classification: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="CREATED")
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    current_step: Mapped[str | None] = mapped_column(String(120), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_info_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    events: Mapped[list["WorkflowEvent"]] = relationship(
        back_populates="workflow", cascade="all, delete-orphan", order_by="WorkflowEvent.created_at"
    )
    agent_runs: Mapped[list["AgentRun"]] = relationship(
        back_populates="workflow", cascade="all, delete-orphan", order_by="AgentRun.started_at"
    )
    plan: Mapped["Plan | None"] = relationship(
        back_populates="workflow", cascade="all, delete-orphan", uselist=False
    )
    execution_records: Mapped[list["ExecutionRecord"]] = relationship(
        back_populates="workflow", cascade="all, delete-orphan"
    )
    verification_records: Mapped[list["VerificationRecord"]] = relationship(
        back_populates="workflow", cascade="all, delete-orphan"
    )
    approval_requests: Mapped[list["ApprovalRequest"]] = relationship(
        back_populates="workflow", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint(
            "state IN ('CREATED', 'VALIDATING', 'PLANNING', 'WAITING_APPROVAL', 'READY', "
            "'RUNNING', 'VERIFYING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED', 'BLOCKED')",
            name="workflow_state",
        ),
        UniqueConstraint("id", "user_id", name="uq_workflows_id_user"),
        Index("ix_workflows_user_state", "user_id", "state"),
    )


class WorkflowEvent(Base):
    """Immutable workflow state transition and lifecycle event."""

    __tablename__ = "workflow_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_state: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    workflow: Mapped["Workflow"] = relationship(back_populates="events")


class AgentRun(Base):
    """Recorded invocation of a bounded agent role within a workflow."""

    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_role: Mapped[str] = mapped_column(String(32), nullable=False)
    model_provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False, default="1.0")
    input_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    output_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="started")
    token_usage_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workflow: Mapped["Workflow"] = relationship(back_populates="agent_runs")

    __table_args__ = (
        CheckConstraint(
            "status IN ('started', 'completed', 'failed', 'timed_out')",
            name="agent_run_status",
        ),
    )


class Plan(Base):
    """Structured execution plan proposed by the Planner and validated by backend."""

    __tablename__ = "plans"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    validation_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    validation_errors_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    workflow: Mapped["Workflow"] = relationship(back_populates="plan")
    steps: Mapped[list["PlanStep"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan", order_by="PlanStep.step_order"
    )

    __table_args__ = (
        CheckConstraint(
            "validation_status IN ('pending', 'valid', 'rejected')",
            name="plan_validation_status",
        ),
    )


class PlanStep(Base):
    """Individual ordered step inside a validated Plan."""

    __tablename__ = "plan_steps"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("plans.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_key: Mapped[str] = mapped_column(String(64), nullable=False)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    dependencies_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    required_capability: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_class: Mapped[str] = mapped_column(String(8), nullable=False)
    expected_output: Mapped[str] = mapped_column(Text, nullable=False)
    verification_criteria: Mapped[str] = mapped_column(Text, nullable=False)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    tool_args_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    policy_decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    policy_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="planned")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    plan: Mapped["Plan"] = relationship(back_populates="steps")

    __table_args__ = (
        CheckConstraint("risk_class IN ('A0', 'A1', 'A2', 'A3')", name="plan_step_risk_class"),
        CheckConstraint(
            "status IN ('planned', 'awaiting_approval', 'approved', 'running', "
            "'verified', 'failed', 'blocked', 'skipped')",
            name="plan_step_status",
        ),
        UniqueConstraint("plan_id", "step_key", name="uq_plan_steps_plan_id_step_key"),
    )


class ExecutionRecord(Base):
    """Durable execution attempt ledger for a plan step."""

    __tablename__ = "execution_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("plans.id", ondelete="CASCADE"), nullable=True
    )
    plan_step_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("plan_steps.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    input_payload_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    verification_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    output_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workflow: Mapped["Workflow"] = relationship(back_populates="execution_records")

    __table_args__ = (
        CheckConstraint(
            "status IN ('started', 'succeeded', 'failed', 'timed_out')",
            name="execution_record_status",
        ),
        CheckConstraint(
            "verification_status IS NULL OR verification_status IN ('passed', 'failed')",
            name="execution_record_verification_status",
        ),
        UniqueConstraint(
            "plan_step_id", "attempt_number", name="uq_execution_records_step_attempt"
        ),
    )


class VerificationRecord(Base):
    """Independent verification outcome for an executed plan step."""

    __tablename__ = "verification_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan_step_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("plan_steps.id", ondelete="CASCADE"), nullable=False
    )
    expected_result: Mapped[str] = mapped_column(Text, nullable=False)
    actual_result: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    failure_explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    workflow: Mapped["Workflow"] = relationship(back_populates="verification_records")

    __table_args__ = (
        CheckConstraint("status IN ('passed', 'failed')", name="verification_status"),
    )


class ApprovalRequest(Base):
    """Human approval gate record bound to user, workflow, plan, step, and payload hash."""

    __tablename__ = "approval_requests"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("plans.id", ondelete="CASCADE"), nullable=True
    )
    plan_step_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("plan_steps.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    capability: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_class: Mapped[str] = mapped_column(String(8), nullable=False)
    action_payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workflow: Mapped["Workflow"] = relationship(back_populates="approval_requests")

    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED', 'REVOKED', 'CONSUMED')",
            name="approval_request_status",
        ),
    )


class ImmutableRevisionError(ValueError):
    """Raised when code attempts to mutate a historical MemoryRevision row."""


class IdentityProfile(Base):
    """Versioned snapshot of a user's identity principles, preferences, and constraints."""

    __tablename__ = "identity_profiles"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    preferred_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    background_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    skills_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    principles_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    preferences_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    constraints_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    reserved_decisions_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("version >= 1", name="identity_profile_version_positive"),
        UniqueConstraint("user_id", "version", name="uq_identity_profiles_user_version"),
        Index(
            "ix_identity_profiles_one_active_per_user",
            "user_id",
            unique=True,
            sqlite_where=text("is_active = 1"),
            postgresql_where=text("is_active = true"),
        ),
        Index("ix_identity_profiles_user_active", "user_id", "is_active"),
    )


class GoalMilestone(Base):
    """Ordered milestone extending an existing user-owned Goal."""

    __tablename__ = "goal_milestones"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    parent_milestone_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, server_default="1.0")
    success_criteria_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    evidence_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="none", server_default="none"
    )
    evidence_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    estimated_effort_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    provenance_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="user_stated", server_default="user_stated"
    )
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["goal_id", "user_id"],
            ["goals.id", "goals.user_id"],
            ondelete="CASCADE",
            name="fk_goal_milestones_goal_user",
        ),
        ForeignKeyConstraint(
            ["parent_milestone_id", "goal_id", "user_id"],
            ["goal_milestones.id", "goal_milestones.goal_id", "goal_milestones.user_id"],
            ondelete="CASCADE",
            name="fk_goal_milestones_parent_owner",
        ),
        UniqueConstraint("id", "user_id", name="uq_goal_milestones_id_user"),
        UniqueConstraint("id", "goal_id", "user_id", name="uq_goal_milestones_id_goal_user"),
        CheckConstraint(
            "parent_milestone_id IS NULL OR parent_milestone_id != id",
            name="goal_milestone_no_self_parent",
        ),
        CheckConstraint(
            "status IN ('pending', 'in_progress', 'blocked', 'completed', 'skipped')",
            name="goal_milestone_status",
        ),
        CheckConstraint(
            "evidence_status IN ('none', 'awaiting_evidence', 'ready_for_review', 'verified')",
            name="goal_milestone_evidence_status",
        ),
        CheckConstraint("weight >= 0.0", name="goal_milestone_weight_non_negative"),
        CheckConstraint("position >= 0", name="goal_milestone_position_non_negative"),
        Index("ix_goal_milestones_goal_position", "goal_id", "position"),
        Index("ix_goal_milestones_user", "user_id"),
    )


class GoalMilestoneDependency(Base):
    """Normalized prerequisite relationship between milestones in the same goal."""

    __tablename__ = "goal_milestone_dependencies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    milestone_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    depends_on_milestone_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["milestone_id", "goal_id", "user_id"],
            ["goal_milestones.id", "goal_milestones.goal_id", "goal_milestones.user_id"],
            ondelete="CASCADE",
            name="fk_goal_dep_milestone_owner",
        ),
        ForeignKeyConstraint(
            ["depends_on_milestone_id", "goal_id", "user_id"],
            ["goal_milestones.id", "goal_milestones.goal_id", "goal_milestones.user_id"],
            ondelete="CASCADE",
            name="fk_goal_dep_prereq_owner",
        ),
        CheckConstraint(
            "milestone_id != depends_on_milestone_id",
            name="goal_milestone_no_self_dep",
        ),
        UniqueConstraint(
            "milestone_id",
            "depends_on_milestone_id",
            name="uq_goal_milestone_dep_pair",
        ),
        Index("ix_goal_milestone_deps_goal", "goal_id", "user_id"),
    )


class GoalProposal(Base):
    """Persistent, owner-scoped AI goal decomposition proposal requiring explicit approval."""

    __tablename__ = "goal_proposals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goal_version_at_creation: Mapped[int] = mapped_column(Integer, nullable=False)
    proposal_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="DRAFTED")
    model_provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    proposal_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    validation_summary_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    missing_information_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["goal_id", "user_id"],
            ["goals.id", "goals.user_id"],
            ondelete="CASCADE",
            name="fk_goal_proposals_goal_user",
        ),
        CheckConstraint(
            "status IN ('DRAFTED', 'VALIDATING', 'READY_FOR_REVIEW', 'APPROVED', "
            "'REJECTED', 'EXPIRED', 'APPLIED', 'FAILED')",
            name="goal_proposal_status",
        ),
        CheckConstraint("proposal_version >= 1", name="goal_proposal_version_positive"),
        CheckConstraint(
            "goal_version_at_creation >= 1",
            name="goal_proposal_goal_version_positive",
        ),
        Index("ix_goal_proposals_user_goal_status", "user_id", "goal_id", "status"),
        Index("ix_goal_proposals_goal_created", "goal_id", "created_at"),
    )


class ProjectContext(Base):
    """Structured architecture and execution context extending an existing Project."""

    __tablename__ = "project_contexts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, unique=True)
    architecture_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    technology_stack_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    current_status: Mapped[str] = mapped_column(String(64), nullable=False, default="active")
    current_blockers_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    next_actions_json: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    context_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "user_id"],
            ["projects.id", "projects.user_id"],
            ondelete="CASCADE",
            name="fk_project_contexts_project_user",
        ),
        CheckConstraint("context_version >= 1", name="project_context_version_positive"),
        Index("ix_project_contexts_user_project", "user_id", "project_id"),
    )


class ProjectDecision(Base):
    """Recorded project-level architecture or design decision (never grants permissions)."""

    __tablename__ = "project_decisions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    alternatives_considered_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="accepted")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "user_id"],
            ["projects.id", "projects.user_id"],
            ondelete="CASCADE",
            name="fk_project_decisions_project_user",
        ),
        CheckConstraint(
            "status IN ('proposed', 'accepted', 'superseded', 'deprecated')",
            name="project_decision_status",
        ),
        Index("ix_project_decisions_project_status", "project_id", "status"),
        Index("ix_project_decisions_user", "user_id"),
    )


class MemoryItem(Base):
    """Core user-owned, provenance-aware persistent memory record."""

    __tablename__ = "memory_items"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_trust: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    source_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    goal_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("goals.id", ondelete="SET NULL"), nullable=True
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    confirmation_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unconfirmed"
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_accessed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    revisions: Mapped[list["MemoryRevision"]] = relationship(
        back_populates="memory",
        cascade="all, delete-orphan",
        order_by="MemoryRevision.revision_number",
    )
    feedback_entries: Mapped[list["MemoryFeedback"]] = relationship(
        back_populates="memory",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_memory_items_id_user"),
        CheckConstraint(
            "category IN ('semantic', 'episodic', 'procedural', 'project', 'goal', 'working')",
            name="memory_category",
        ),
        CheckConstraint(
            "provenance_type IN ('user_stated', 'user_confirmed', 'document_derived', "
            "'workflow_derived', 'external_import', 'ai_inferred')",
            name="memory_provenance_type",
        ),
        CheckConstraint(
            "source_trust IN ('high', 'medium', 'low', 'untrusted')",
            name="memory_source_trust",
        ),
        CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="memory_confidence_range",
        ),
        CheckConstraint(
            "confirmation_status IN ('confirmed', 'unconfirmed', 'rejected')",
            name="memory_confirmation_status",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'superseded', 'archived')",
            name="memory_status",
        ),
        CheckConstraint("revision_number >= 1", name="memory_revision_positive"),
        CheckConstraint(
            "category != 'working' OR expires_at IS NOT NULL",
            name="working_memory_requires_expiration",
        ),
        Index("ix_memory_items_user_cat_status", "user_id", "category", "status"),
        Index("ix_memory_items_user_hash", "user_id", "content_hash"),
        Index("ix_memory_items_expires", "expires_at"),
    )


class MemoryRevision(Base):
    """Immutable historical revision record for a MemoryItem."""

    __tablename__ = "memory_revisions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    memory_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_content: Mapped[str] = mapped_column(Text, nullable=False)
    change_source: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False, default="user")
    source_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    memory: Mapped["MemoryItem"] = relationship(back_populates="revisions")

    __table_args__ = (
        ForeignKeyConstraint(
            ["memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_revisions_memory_user",
        ),
        UniqueConstraint("memory_id", "revision_number", name="uq_memory_revisions_mem_rev"),
        CheckConstraint("revision_number >= 1", name="memory_revision_num_positive"),
        CheckConstraint(
            "actor_type IN ('user', 'system', 'curator')",
            name="memory_revision_actor_type",
        ),
        Index("ix_memory_revisions_user", "user_id"),
    )


@event.listens_for(MemoryRevision, "before_update", propagate=True)
def _prevent_memory_revision_update(*_args: object) -> None:
    """Enforce append-only immutability on MemoryRevision records."""
    raise ImmutableRevisionError("MemoryRevision records are immutable and cannot be updated.")


class MemoryRelationship(Base):
    """Owner-scoped directed relationship between two MemoryItems."""

    __tablename__ = "memory_relationships"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_memory_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    target_memory_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    relation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["source_memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_rel_source_user",
        ),
        ForeignKeyConstraint(
            ["target_memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_rel_target_user",
        ),
        CheckConstraint("source_memory_id != target_memory_id", name="no_self_memory_relationship"),
        CheckConstraint(
            "relation_type IN ('related_to', 'derived_from', 'contradicts', "
            "'supersedes', 'belongs_to_project', 'supports_goal')",
            name="memory_relationship_type",
        ),
        UniqueConstraint(
            "source_memory_id",
            "target_memory_id",
            "relation_type",
            name="uq_memory_rel_src_tgt_type",
        ),
        Index("ix_memory_rel_user", "user_id"),
    )


class MemoryAccessLog(Base):
    """Content-free audit-friendly access log for memory operations."""

    __tablename__ = "memory_access_logs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    memory_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    operation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_access_logs_memory_user",
        ),
        CheckConstraint(
            "operation_type IN ('retrieval', 'creation', 'update', 'confirmation', "
            "'archive', 'deletion', 'feedback')",
            name="memory_access_operation_type",
        ),
        Index("ix_memory_access_logs_user_created", "user_id", "created_at"),
        Index("ix_memory_access_logs_memory", "memory_id"),
    )


class MemoryFeedback(Base):
    """User feedback on a MemoryItem (informs future Phase 5C curation; never auto-mutates)."""

    __tablename__ = "memory_feedback"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    memory_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    feedback_type: Mapped[str] = mapped_column(String(32), nullable=False)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    memory: Mapped["MemoryItem"] = relationship(back_populates="feedback_entries")

    __table_args__ = (
        ForeignKeyConstraint(
            ["memory_id", "user_id"],
            ["memory_items.id", "memory_items.user_id"],
            ondelete="CASCADE",
            name="fk_memory_feedback_memory_user",
        ),
        CheckConstraint(
            "feedback_type IN ('correct', 'incorrect', 'outdated', 'not_useful', 'do_not_use')",
            name="memory_feedback_type",
        ),
        Index("ix_memory_feedback_memory", "memory_id"),
        Index("ix_memory_feedback_user", "user_id"),
    )


class TaskGoalLink(Base):
    """Owner-scoped multi-goal association for tasks contributing to multiple goals."""

    __tablename__ = "task_goal_links"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    contribution_weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1.0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    task: Mapped["Task"] = relationship(back_populates="goal_links")

    __table_args__ = (
        ForeignKeyConstraint(
            ["task_id", "user_id"],
            ["tasks.id", "tasks.user_id"],
            ondelete="CASCADE",
            name="fk_task_goal_links_task_user",
        ),
        ForeignKeyConstraint(
            ["goal_id", "user_id"],
            ["goals.id", "goals.user_id"],
            ondelete="CASCADE",
            name="fk_task_goal_links_goal_user",
        ),
        UniqueConstraint("task_id", "goal_id", name="uq_task_goal_links_pair"),
        CheckConstraint(
            "contribution_weight > 0.0 AND contribution_weight <= 1.0",
            name="task_goal_link_weight_range",
        ),
        Index("ix_task_goal_links_user_goal", "user_id", "goal_id"),
    )


class PlanningCapacitySettings(Base):
    """Explicit user-configured daily/weekly availability and planning constraints."""

    __tablename__ = "planning_capacity_settings"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    weekday_capacity_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    weekend_capacity_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    weekly_capacity_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    buffer_ratio: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.15, server_default="0.15"
    )
    max_domain_share_ratio: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.60, server_default="0.60"
    )
    existing_commitments_hours_per_day: Mapped[dict[str, float]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    day_off_dates_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "weekday_capacity_hours IS NULL OR "
            "(weekday_capacity_hours >= 0.0 AND weekday_capacity_hours <= 16.0)",
            name="planning_weekday_cap_range",
        ),
        CheckConstraint(
            "weekend_capacity_hours IS NULL OR "
            "(weekend_capacity_hours >= 0.0 AND weekend_capacity_hours <= 16.0)",
            name="planning_weekend_cap_range",
        ),
        CheckConstraint(
            "weekly_capacity_hours IS NULL OR "
            "(weekly_capacity_hours >= 0.0 AND weekly_capacity_hours <= 112.0)",
            name="planning_weekly_cap_range",
        ),
        CheckConstraint(
            "buffer_ratio >= 0.0 AND buffer_ratio <= 0.5",
            name="planning_buffer_ratio_range",
        ),
        CheckConstraint(
            "max_domain_share_ratio >= 0.25 AND max_domain_share_ratio <= 1.0",
            name="planning_domain_share_range",
        ),
        CheckConstraint("version >= 1", name="planning_capacity_version_positive"),
    )


class PlanningPlan(Base):
    """Persistent owner-scoped daily/weekly/goal/domain plan snapshot."""

    __tablename__ = "planning_plans"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    horizon: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_domain: Mapped[str | None] = mapped_column(String(32), nullable=True)
    scope_goal_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="DRAFT")
    plan_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    supersedes_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("planning_plans.id", ondelete="SET NULL"), nullable=True
    )
    source_state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    scoring_model_version: Mapped[str] = mapped_column(
        String(32), nullable=False, default="6d.1.v1", server_default="6d.1.v1"
    )
    capacity_snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    capacity_summary_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    cross_domain_summary_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    ai_advisory_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    missing_information_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    approval_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    stale_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stale_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    items: Mapped[list["PlanningPlanItem"]] = relationship(
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="PlanningPlanItem.rank_position",
    )

    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_planning_plans_id_user"),
        ForeignKeyConstraint(
            ["scope_goal_id", "user_id"],
            ["goals.id", "goals.user_id"],
            name="fk_planning_plans_scope_goal_user",
        ),
        CheckConstraint(
            "horizon IN ('daily', 'weekly', 'goal', 'domain', 'cross_domain')",
            name="planning_plan_horizon",
        ),
        CheckConstraint(
            "scope_domain IS NULL OR scope_domain IN "
            "('career', 'learning', 'projects', 'personal')",
            name="planning_plan_scope_domain",
        ),
        CheckConstraint(
            "status IN ('DRAFT', 'READY_FOR_REVIEW', 'APPROVED', 'REJECTED', "
            "'SUPERSEDED', 'EXPIRED', 'STALE')",
            name="planning_plan_status",
        ),
        CheckConstraint("end_date >= start_date", name="planning_plan_date_order"),
        CheckConstraint("plan_version >= 1", name="planning_plan_version_positive"),
        Index("ix_planning_plans_user_horizon_status", "user_id", "horizon", "status"),
        Index(
            "uq_planning_plans_one_approved_per_scope",
            "user_id",
            "horizon",
            "start_date",
            "end_date",
            "scope_domain",
            "scope_goal_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("status = 'APPROVED'"),
            sqlite_where=text("status = 'APPROVED'"),
        ),
    )


class PlanningPlanItem(Base):
    """Normalized task/milestone allocation row belonging to a PlanningPlan."""

    __tablename__ = "planning_plan_items"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    task_title: Mapped[str] = mapped_column(
        String(240), nullable=False, default="", server_default=""
    )
    milestone_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    goal_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    domain: Mapped[str] = mapped_column(String(32), nullable=False)
    scheduled_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    bucket: Mapped[str] = mapped_column(String(32), nullable=False)
    rank_position: Mapped[int] = mapped_column(Integer, nullable=False)
    priority_score: Mapped[float] = mapped_column(Float, nullable=False)
    estimated_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_user_pinned: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    score_breakdown_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    explanation_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    blocker_reasons_json: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    plan: Mapped["PlanningPlan"] = relationship(back_populates="items")

    __table_args__ = (
        UniqueConstraint("id", "plan_id", "user_id", name="uq_planning_items_id_plan_user"),
        ForeignKeyConstraint(
            ["plan_id", "user_id"],
            ["planning_plans.id", "planning_plans.user_id"],
            ondelete="CASCADE",
            name="fk_planning_items_plan_user",
        ),
        ForeignKeyConstraint(
            ["task_id", "user_id"],
            ["tasks.id", "tasks.user_id"],
            name="fk_planning_items_task_user",
        ),
        ForeignKeyConstraint(
            ["milestone_id", "user_id"],
            ["goal_milestones.id", "goal_milestones.user_id"],
            name="fk_planning_items_milestone_user",
        ),
        CheckConstraint(
            "domain IN ('career', 'learning', 'projects', 'personal', 'unclassified')",
            name="planning_item_domain",
        ),
        CheckConstraint(
            "bucket IN ('must_do', 'should_do', 'optional', 'deferred', 'blocked')",
            name="planning_item_bucket",
        ),
        CheckConstraint("rank_position >= 1", name="planning_item_rank_positive"),
        CheckConstraint(
            "priority_score >= 0.0 AND priority_score <= 100.0",
            name="planning_item_score_range",
        ),
        Index("ix_planning_items_plan_rank", "plan_id", "rank_position"),
    )


class PlanningInputFence(Base):
    """Per-owner monotonic revision fence for serializing planning approvals vs source edits."""

    __tablename__ = "planning_input_fences"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    input_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("input_version >= 1", name="planning_input_fence_version_positive"),
    )


class PlanningExecutionBatch(Base):
    """Execution batch bridging an approved PlanningPlan to controlled workflow execution."""

    __tablename__ = "planning_execution_batches"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    planning_plan_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    planning_plan_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    retry_of_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    active_chunk_token: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    chunk_owner_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    chunk_lease_acquired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    chunk_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    total_items: Mapped[int] = mapped_column(Integer, nullable=False)
    eligible_items: Mapped[int] = mapped_column(Integer, nullable=False)
    blocked_items: Mapped[int] = mapped_column(Integer, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    items: Mapped[list["PlanningExecutionItem"]] = relationship(
        back_populates="batch",
        foreign_keys="[PlanningExecutionItem.batch_id]",
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["planning_plan_id", "user_id"],
            ["planning_plans.id", "planning_plans.user_id"],
            ondelete="RESTRICT",
            name="fk_peb_plan_user",
        ),
        ForeignKeyConstraint(
            ["retry_of_batch_id", "planning_plan_id", "user_id"],
            [
                "planning_execution_batches.id",
                "planning_execution_batches.planning_plan_id",
                "planning_execution_batches.user_id",
            ],
            ondelete="RESTRICT",
            name="fk_peb_retry_batch_plan_user",
        ),
        UniqueConstraint("id", "user_id", name="uq_planning_exec_batches_id_user"),
        UniqueConstraint(
            "id", "planning_plan_id", "user_id", name="uq_planning_exec_batches_id_plan_user"
        ),
        UniqueConstraint("user_id", "idempotency_key", name="uq_planning_exec_batches_user_idem"),
        CheckConstraint("total_items >= 0", name="ck_peb_total_items_nonneg"),
        CheckConstraint("eligible_items >= 0", name="ck_peb_eligible_items_nonneg"),
        CheckConstraint("blocked_items >= 0", name="ck_peb_blocked_items_nonneg"),
        CheckConstraint(
            "status IN ('PREPARED', 'AWAITING_AUTHORIZATION', 'AUTHORIZED', 'RUNNING', "
            "'CANCELLING', 'PARTIAL_SUCCESS', 'SUCCEEDED', 'FAILED', 'CANCELLED', "
            "'SUPERSEDED_BLOCKED', 'EXPIRED')",
            name="ck_peb_status",
        ),
        CheckConstraint(
            "(active_chunk_token IS NULL AND chunk_owner_id IS NULL "
            "AND chunk_lease_acquired_at IS NULL AND chunk_lease_expires_at IS NULL) "
            "OR (active_chunk_token IS NOT NULL AND chunk_owner_id IS NOT NULL "
            "AND chunk_lease_acquired_at IS NOT NULL AND chunk_lease_expires_at IS NOT NULL "
            "AND chunk_lease_expires_at > chunk_lease_acquired_at)",
            name="ck_peb_chunk_lease_consistency",
        ),
        CheckConstraint(
            "status NOT IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'SUPERSEDED_BLOCKED', "
            "'EXPIRED', 'PARTIAL_SUCCESS') OR active_chunk_token IS NULL",
            name="ck_peb_terminal_no_lease",
        ),
        Index("ix_peb_user_status", "user_id", "status"),
    )


class PlanningExecutionItem(Base):
    """Per-plan-item execution, outcome, verification, and resolution state."""

    __tablename__ = "planning_execution_items"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    planning_plan_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    planning_plan_item_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    retried_from_item_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    goal_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    milestone_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    execution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    execution_outcome: Mapped[str] = mapped_column(
        String(32), nullable=False, default="NOT_STARTED", server_default="NOT_STARTED"
    )
    verification_outcome: Mapped[str] = mapped_column(
        String(32), nullable=False, default="NOT_RUN", server_default="NOT_RUN"
    )
    retry_eligible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    resolution_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    resolution_evidence_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSONType, nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_number: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    evidence_submitted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    evidence_reference: Mapped[str | None] = mapped_column(String(256), nullable=True)
    progress_reconciled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    blocker_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    batch: Mapped["PlanningExecutionBatch"] = relationship(
        back_populates="items",
        foreign_keys=[batch_id],
    )
    resolutions: Mapped[list["PlanningExecutionResolution"]] = relationship(
        back_populates="execution_item",
        order_by="PlanningExecutionResolution.sequence_number",
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["batch_id", "planning_plan_id", "user_id"],
            [
                "planning_execution_batches.id",
                "planning_execution_batches.planning_plan_id",
                "planning_execution_batches.user_id",
            ],
            ondelete="RESTRICT",
            name="fk_pei_batch_plan_user",
        ),
        ForeignKeyConstraint(
            ["planning_plan_item_id", "planning_plan_id", "user_id"],
            [
                "planning_plan_items.id",
                "planning_plan_items.plan_id",
                "planning_plan_items.user_id",
            ],
            ondelete="RESTRICT",
            name="fk_pei_plan_item_plan_user",
        ),
        ForeignKeyConstraint(
            ["retried_from_item_id", "planning_plan_item_id", "planning_plan_id", "user_id"],
            [
                "planning_execution_items.id",
                "planning_execution_items.planning_plan_item_id",
                "planning_execution_items.planning_plan_id",
                "planning_execution_items.user_id",
            ],
            ondelete="RESTRICT",
            name="fk_pei_retry_item_lineage",
        ),
        ForeignKeyConstraint(
            ["task_id", "user_id"],
            ["tasks.id", "tasks.user_id"],
            ondelete="SET NULL",
            name="fk_pei_task_user",
        ),
        ForeignKeyConstraint(
            ["goal_id", "user_id"],
            ["goals.id", "goals.user_id"],
            ondelete="SET NULL",
            name="fk_pei_goal_user",
        ),
        ForeignKeyConstraint(
            ["milestone_id", "goal_id", "user_id"],
            ["goal_milestones.id", "goal_milestones.goal_id", "goal_milestones.user_id"],
            ondelete="SET NULL",
            name="fk_pei_milestone_goal_user",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "user_id"],
            ["workflows.id", "workflows.user_id"],
            ondelete="RESTRICT",
            name="fk_pei_workflow_user",
        ),
        UniqueConstraint("id", "user_id", name="uq_pei_id_user"),
        UniqueConstraint(
            "id",
            "planning_plan_item_id",
            "planning_plan_id",
            "user_id",
            name="uq_pei_lineage_target",
        ),
        UniqueConstraint("retried_from_item_id", name="uq_pei_retried_from_item"),
        UniqueConstraint(
            "planning_plan_item_id",
            "attempt_number",
            name="uq_planning_exec_items_plan_item_attempt",
        ),
        CheckConstraint("attempt_number >= 1", name="ck_pei_attempt_number_positive"),
        CheckConstraint(
            "milestone_id IS NULL OR goal_id IS NOT NULL",
            name="ck_pei_milestone_requires_goal",
        ),
        CheckConstraint(
            "execution_status NOT IN ('CLAIMED', 'RUNNING', 'OUTCOME_UNCERTAIN', "
            "'VERIFIED', 'RECONCILED') OR workflow_id IS NOT NULL",
            name="ck_pei_claimed_requires_workflow",
        ),
        CheckConstraint(
            "(retried_from_item_id IS NULL AND attempt_number = 1) "
            "OR (retried_from_item_id IS NOT NULL AND attempt_number > 1)",
            name="ck_pei_retry_attempt_match",
        ),
        CheckConstraint(
            "execution_status IN ('PENDING_ELIGIBILITY', 'BLOCKED', 'SKIPPED', "
            "'WORKFLOW_CREATED', 'AWAITING_APPROVAL', 'READY', 'CLAIMED', 'RUNNING', "
            "'OUTCOME_UNCERTAIN', 'VERIFIED', 'FAILED', 'CANCELLED', 'RECONCILED')",
            name="ck_pei_status",
        ),
        CheckConstraint(
            "execution_outcome IN ('NOT_STARTED', 'NOT_EXECUTED', 'DISPATCHED', "
            "'EXECUTED', 'UNCERTAIN')",
            name="ck_pei_execution_outcome",
        ),
        CheckConstraint(
            "verification_outcome IN ('NOT_RUN', 'PASSED', 'FAILED')",
            name="ck_pei_verification_outcome",
        ),
        CheckConstraint(
            "retry_eligible = (execution_status = 'FAILED' "
            "AND execution_outcome = 'NOT_EXECUTED')",
            name="ck_pei_retry_safety",
        ),
        CheckConstraint(
            "(execution_status IN ('PENDING_ELIGIBILITY', 'BLOCKED', 'SKIPPED', "
            "'WORKFLOW_CREATED', 'AWAITING_APPROVAL', 'READY', 'CANCELLED', 'CLAIMED') "
            "AND execution_outcome = 'NOT_STARTED' AND verification_outcome = 'NOT_RUN') "
            "OR (execution_status = 'RUNNING' AND execution_outcome = 'DISPATCHED' "
            "AND verification_outcome = 'NOT_RUN') "
            "OR (execution_status = 'OUTCOME_UNCERTAIN' AND execution_outcome = 'UNCERTAIN' "
            "AND verification_outcome = 'NOT_RUN') "
            "OR (execution_status IN ('VERIFIED', 'RECONCILED') "
            "AND execution_outcome = 'EXECUTED' AND verification_outcome = 'PASSED') "
            "OR (execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED' "
            "AND verification_outcome = 'NOT_RUN') "
            "OR (execution_status = 'FAILED' AND execution_outcome = 'EXECUTED' "
            "AND verification_outcome = 'FAILED')",
            name="ck_pei_outcome_status_consistency",
        ),
        Index(
            "uq_planning_exec_items_active_plan_item",
            "planning_plan_item_id",
            unique=True,
            postgresql_where=text(
                "execution_status NOT IN ('CANCELLED', 'FAILED', 'BLOCKED', 'SKIPPED')"
            ),
            sqlite_where=text(
                "execution_status NOT IN ('CANCELLED', 'FAILED', 'BLOCKED', 'SKIPPED')"
            ),
        ),
        Index(
            "uq_planning_exec_items_workflow",
            "workflow_id",
            unique=True,
            postgresql_where=text("workflow_id IS NOT NULL"),
            sqlite_where=text("workflow_id IS NOT NULL"),
        ),
    )


class PlanningExecutionResolution(Base):
    """Append-only resolution history for OUTCOME_UNCERTAIN execution items."""

    __tablename__ = "planning_execution_resolutions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    execution_item_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    resolution_outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(64), nullable=False)
    proof_ref: Mapped[str] = mapped_column(String(256), nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    supersedes_resolution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    supersession_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    execution_item: Mapped["PlanningExecutionItem"] = relationship(
        back_populates="resolutions",
        foreign_keys=[execution_item_id],
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["execution_item_id", "user_id"],
            ["planning_execution_items.id", "planning_execution_items.user_id"],
            ondelete="RESTRICT",
            name="fk_per_item_user",
        ),
        UniqueConstraint("id", "execution_item_id", "user_id", name="uq_per_id_item_user"),
        ForeignKeyConstraint(
            ["supersedes_resolution_id", "execution_item_id", "user_id"],
            [
                "planning_execution_resolutions.id",
                "planning_execution_resolutions.execution_item_id",
                "planning_execution_resolutions.user_id",
            ],
            ondelete="RESTRICT",
            name="fk_per_supersedes",
        ),
        UniqueConstraint("supersedes_resolution_id", name="uq_per_supersedes"),
        UniqueConstraint("execution_item_id", "sequence_number", name="uq_per_item_seq"),
        CheckConstraint("sequence_number >= 1", name="ck_per_sequence_positive"),
        CheckConstraint(
            "resolution_outcome IN ('STILL_UNKNOWN', 'CONFIRMED_NOT_EXECUTED', "
            "'CONFIRMED_EXECUTED')",
            name="ck_per_resolution_outcome",
        ),
        CheckConstraint(
            "(supersedes_resolution_id IS NULL AND sequence_number = 1) "
            "OR (supersedes_resolution_id IS NOT NULL AND sequence_number > 1 "
            "AND supersession_reason IS NOT NULL)",
            name="ck_per_supersession_consistency",
        ),
    )
