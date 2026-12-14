"""Phase 6C Domain Intelligence Layer: Shared Interface & Four Domain Services."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Goal, ProjectContext, User
from app.orchestration.prompts import ROLE_SYSTEM_PROMPTS, build_untrusted_user_prompt
from app.orchestration.provider import (
    ModelProvider,
    ProviderError,
    ProviderTimeoutError,
    RetryableProviderError,
    StructuredGenerationRequest,
)
from app.schemas.domains import (
    CareerDomainFocus,
    DomainBlockerItem,
    DomainCommitmentItem,
    DomainContextResponse,
    DomainFocus,
    DomainListResponse,
    DomainObservation,
    DomainRecommendationProposal,
    DomainSummaryItem,
    DomainSummaryResponse,
    LearningDomainFocus,
    PersonalDomainFocus,
    PrimaryDomain,
    ProjectsDomainFocus,
)
from app.schemas.goal_intelligence import (
    GoalHealthResponse,
    MilestoneDependencyGraphResponse,
)
from app.schemas.personal_context import (
    DomainContextSummary,
    PersonalContextOptions,
    PersonalContextResponse,
    UnifiedIdentityContext,
)
from app.services.goal_progress import (
    compute_goal_health,
    get_milestone_dependency_graph,
)
from app.services.identity_privacy import sanitize_identity_for_domain
from app.services.personal_context import build_personal_context

logger = logging.getLogger("paios.domain_intelligence")

PRIMARY_DOMAINS: tuple[PrimaryDomain, ...] = ("career", "learning", "projects", "personal")
_DOMAIN_AI_TIMEOUT_SECONDS = 30.0


class DomainIntelligenceService(Protocol):
    """Shared interface for all four domain intelligence services."""

    domain: PrimaryDomain

    def build_context(
        self,
        db: Session,
        *,
        user: User,
        query: str = "",
        max_items: int = 10,
        max_serialized_bytes: int = 32768,
        include_ai: bool = False,
        provider: ModelProvider | None = None,
    ) -> DomainContextResponse: ...

    def build_summary(
        self,
        db: Session,
        *,
        user: User,
        max_items: int = 10,
    ) -> DomainSummaryResponse: ...


def _collect_domain_intelligence_data(
    db: Session,
    *,
    user: User,
    domain: PrimaryDomain,
    query: str = "",
    max_items: int = 10,
    max_serialized_bytes: int = 32768,
) -> tuple[
    PersonalContextResponse,
    list[GoalHealthResponse],
    list[MilestoneDependencyGraphResponse],
    list[DomainBlockerItem],
    list[DomainCommitmentItem],
    list[DomainObservation],
]:
    """Assemble owner-scoped PersonalContext + deterministic goal health, blockers, commitments."""
    ctx = build_personal_context(
        db,
        user=user,
        options=PersonalContextOptions(
            scope=domain,
            query=query,
            max_items=max_items,
            max_serialized_bytes=max_serialized_bytes,
        ),
    )

    goal_ids = [g.id for g in ctx.active_goals]
    goals_by_id: dict[uuid.UUID, Goal] = {}
    if goal_ids:
        goal_rows = list(
            db.scalars(
                select(Goal).where(Goal.user_id == user.id, Goal.id.in_(goal_ids))
            ).all()
        )
        goals_by_id = {g.id: g for g in goal_rows}

    health_list: list[GoalHealthResponse] = []
    dep_graphs: list[MilestoneDependencyGraphResponse] = []
    blockers: list[DomainBlockerItem] = []

    for g_item in ctx.active_goals:
        g_row = goals_by_id.get(g_item.id)
        if g_row is None:
            continue
        hlth = compute_goal_health(db, user_id=user.id, goal=g_row)
        health_list.append(hlth)
        graph = get_milestone_dependency_graph(db, user_id=user.id, goal_id=g_row.id)
        dep_graphs.append(graph)

        if hlth.health_state in ("BLOCKED", "OVERDUE", "AT_RISK"):
            sev: str = (
                "blocked"
                if hlth.health_state == "BLOCKED"
                else ("overdue" if hlth.health_state == "OVERDUE" else "at_risk")
            )
            blockers.append(
                DomainBlockerItem(
                    entity_type="goal",
                    entity_id=str(g_row.id),
                    title=g_row.title,
                    reason=hlth.explanation,
                    severity=sev,  # type: ignore[arg-type]
                )
            )
        for ms in graph.milestones:
            if ms.status == "blocked":
                blockers.append(
                    DomainBlockerItem(
                        entity_type="goal_milestone",
                        entity_id=str(ms.id),
                        title=ms.title,
                        reason="Milestone is marked blocked.",
                        severity="blocked",
                    )
                )

    for conflict in ctx.unresolved_contradictions:
        blockers.append(
            DomainBlockerItem(
                entity_type="memory_conflict",
                entity_id=str(conflict.memory_id),
                title=conflict.memory_title,
                reason=f"Unresolved conflict with memory '{conflict.conflicting_memory_title}'.",
                severity="conflict",
            )
        )

    commitments: list[DomainCommitmentItem] = []
    for t in ctx.relevant_tasks:
        if t.status in ("pending", "in_progress"):
            commitments.append(
                DomainCommitmentItem(
                    entity_type="task",
                    entity_id=t.id,
                    title=t.title,
                    status=t.status,
                    due_or_target_date=t.due_date.date() if t.due_date else None,
                    priority=t.priority,
                )
            )
    for ms_item in ctx.relevant_milestones:
        if ms_item.status in ("pending", "in_progress", "blocked"):
            commitments.append(
                DomainCommitmentItem(
                    entity_type="milestone",
                    entity_id=ms_item.id,
                    title=ms_item.title,
                    status=ms_item.status,
                    due_or_target_date=ms_item.target_date,
                )
            )

    observations: list[DomainObservation] = []
    if ctx.active_goals:
        measurable = [
            g.completion_percentage
            for g in ctx.active_goals
            if g.measurable and g.completion_percentage is not None
        ]
        if measurable:
            avg_pct = round(sum(measurable) / len(measurable), 2)
            observations.append(
                DomainObservation(
                    kind="deterministic_fact",
                    provenance_type="system_derived",
                    title="Measurable Goal Progress",
                    detail=(
                        f"{len(measurable)}/{len(ctx.active_goals)} active goals have "
                        f"measurable milestones (average completion {avg_pct}%)."
                    ),
                    supporting_entity_ids=[str(g.id) for g in ctx.active_goals],
                )
            )
        else:
            observations.append(
                DomainObservation(
                    kind="deterministic_fact",
                    provenance_type="system_derived",
                    title="Unmeasurable Active Goals",
                    detail=(
                        f"{len(ctx.active_goals)} active goal(s) currently have no measurable "
                        "milestones."
                    ),
                    supporting_entity_ids=[str(g.id) for g in ctx.active_goals],
                )
            )

    if blockers:
        observations.append(
            DomainObservation(
                kind="deterministic_fact",
                provenance_type="system_derived",
                title="Active Domain Blockers",
                detail=f"{len(blockers)} blocker(s) or risk(s) detected in {domain}.",
                supporting_entity_ids=[b.entity_id for b in blockers[:5]],
            )
        )

    return ctx, health_list, dep_graphs, blockers, commitments, observations


def _generate_advisory_insights(
    *,
    domain: PrimaryDomain,
    ctx: PersonalContextResponse,
    blockers: list[DomainBlockerItem],
    commitments: list[DomainCommitmentItem],
    provider: ModelProvider | None,
) -> tuple[list[DomainObservation], str, list[DomainObservation]]:
    """Request bounded advisory insights from ModelProvider; never fabricate on failure."""
    if provider is None:
        return [], "unavailable_fallback_deterministic", []

    prompt = build_untrusted_user_prompt(
        user_request=(
            f"Analyze the '{domain}' domain snapshot and return concise advisory observations, "
            "recommendations, identified_gaps, and missing_information."
        ),
        context_data={
            "domain": domain,
            "goals": [g.model_dump(mode="json") for g in ctx.active_goals[:5]],
            "projects": [p.model_dump(mode="json") for p in ctx.associated_projects[:5]],
            "tasks": [t.model_dump(mode="json") for t in ctx.relevant_tasks[:5]],
            "blockers": [b.model_dump(mode="json") for b in blockers[:5]],
            "commitments": [c.model_dump(mode="json") for c in commitments[:5]],
        },
        memory_context={
            "memories": [
                {"id": str(m.id), "title": m.title, "content": m.content}
                for m in ctx.relevant_memories[:5]
            ]
        },
    )
    req = StructuredGenerationRequest(
        agent_role="domain_intelligence",
        system_prompt=ROLE_SYSTEM_PROMPTS["domain_intelligence"],
        user_prompt=prompt,
        timeout_seconds=_DOMAIN_AI_TIMEOUT_SECONDS,
    )
    try:
        res = provider.generate_structured(req, DomainRecommendationProposal)
    except (ProviderError, ProviderTimeoutError, RetryableProviderError) as exc:
        logger.warning(
            "Domain intelligence AI advisory unavailable for domain=%s: %s",
            domain,
            type(exc).__name__,
        )
        return [], "unavailable_fallback_deterministic", []

    ai_obs: list[DomainObservation] = []
    for text in res.output.observations[:5]:
        if text.strip():
            ai_obs.append(
                DomainObservation(
                    kind="ai_recommendation",
                    provenance_type="ai_inferred",
                    title="AI Advisory Observation",
                    detail=text.strip()[:1000],
                    confidence=0.6,
                )
            )
    for text in res.output.recommendations[:5]:
        if text.strip():
            ai_obs.append(
                DomainObservation(
                    kind="ai_recommendation",
                    provenance_type="ai_inferred",
                    title="AI Recommendation",
                    detail=text.strip()[:1000],
                    confidence=0.6,
                )
            )
    gaps = [
        DomainObservation(
            kind="ai_recommendation",
            provenance_type="ai_inferred",
            title="AI-Inferred Gap",
            detail=g.strip()[:1000],
            confidence=0.6,
        )
        for g in res.output.identified_gaps[:5]
        if isinstance(g, str) and g.strip()
    ]
    return ai_obs, "succeeded", gaps


class _BaseDomainIntelligenceService:
    """Shared implementation for the four primary domain intelligence services."""

    domain: PrimaryDomain

    def _build_domain_focus(
        self,
        db: Session,
        *,
        user: User,
        ctx: PersonalContextResponse,
        safe_identity: UnifiedIdentityContext,
        dep_graphs: list[MilestoneDependencyGraphResponse],
        blockers: list[DomainBlockerItem],
        commitments: list[DomainCommitmentItem],
        ai_gaps: list[DomainObservation],
    ) -> DomainFocus:
        raise NotImplementedError

    def build_context(
        self,
        db: Session,
        *,
        user: User,
        query: str = "",
        max_items: int = 10,
        max_serialized_bytes: int = 32768,
        include_ai: bool = False,
        provider: ModelProvider | None = None,
    ) -> DomainContextResponse:
        ctx, health_list, dep_graphs, blockers, commitments, observations = (
            _collect_domain_intelligence_data(
                db,
                user=user,
                domain=self.domain,
                query=query,
                max_items=max_items,
                max_serialized_bytes=max_serialized_bytes,
            )
        )
        safe_identity = sanitize_identity_for_domain(ctx.identity, domain=self.domain)

        ai_recommendations: list[DomainObservation] = []
        provider_status: str = "not_requested"
        ai_gaps: list[DomainObservation] = []
        if include_ai:
            ai_recommendations, provider_status, ai_gaps = _generate_advisory_insights(
                domain=self.domain,
                ctx=ctx,
                blockers=blockers,
                commitments=commitments,
                provider=provider,
            )

        focus = self._build_domain_focus(
            db,
            user=user,
            ctx=ctx,
            safe_identity=safe_identity,
            dep_graphs=dep_graphs,
            blockers=blockers,
            commitments=commitments,
            ai_gaps=ai_gaps,
        )

        return DomainContextResponse(
            domain=self.domain,
            generated_at=datetime.now(UTC),
            identity_summary=safe_identity,
            goals=ctx.active_goals,
            goal_health=health_list,
            milestones=ctx.relevant_milestones,
            milestone_dependencies=dep_graphs,
            projects=ctx.associated_projects,
            tasks=ctx.relevant_tasks,
            decisions=ctx.relevant_decisions,
            memories=ctx.relevant_memories,
            outstanding_commitments=commitments,
            blockers=blockers,
            unresolved_contradictions=ctx.unresolved_contradictions,
            missing_information=ctx.missing_information,
            deterministic_observations=observations,
            ai_recommendations=ai_recommendations,
            provider_status=provider_status,  # type: ignore[arg-type]
            domain_focus=focus,
            limits=ctx.limits,
        )

    def build_summary(
        self,
        db: Session,
        *,
        user: User,
        max_items: int = 10,
    ) -> DomainSummaryResponse:
        ctx, _health_list, _dep_graphs, blockers, commitments, observations = (
            _collect_domain_intelligence_data(
                db,
                user=user,
                domain=self.domain,
                max_items=max_items,
            )
        )
        measurable = [
            g.completion_percentage
            for g in ctx.active_goals
            if g.measurable and g.completion_percentage is not None
        ]
        avg_pct = round(sum(measurable) / len(measurable), 2) if measurable else None
        dom_sum = next(
            (s for s in ctx.domain_summaries if s.domain == self.domain),
            DomainContextSummary(domain=self.domain),
        )
        summary = DomainSummaryItem(
            domain=self.domain,
            goal_count=dom_sum.goal_count,
            measurable_goal_count=len(measurable),
            average_completion_percentage=avg_pct,
            milestone_count=dom_sum.milestone_count,
            project_count=dom_sum.project_count,
            task_count=dom_sum.task_count,
            decision_count=dom_sum.decision_count,
            memory_count=dom_sum.memory_count,
            blocker_count=len(blockers),
            commitment_count=len(commitments),
            has_sufficient_context=dom_sum.has_sufficient_context,
            missing_information_count=len(ctx.missing_information),
        )
        return DomainSummaryResponse(
            generated_at=datetime.now(UTC),
            summary=summary,
            top_blockers=blockers[:5],
            top_commitments=commitments[:5],
            deterministic_observations=observations,
            missing_information=ctx.missing_information,
        )


class CareerIntelligenceService(_BaseDomainIntelligenceService):
    """Career domain intelligence over verified goals, skills, projects, and memories."""

    domain: PrimaryDomain = "career"

    def _build_domain_focus(
        self,
        db: Session,
        *,
        user: User,
        ctx: PersonalContextResponse,
        safe_identity: UnifiedIdentityContext,
        dep_graphs: list[MilestoneDependencyGraphResponse],
        blockers: list[DomainBlockerItem],
        commitments: list[DomainCommitmentItem],
        ai_gaps: list[DomainObservation],
    ) -> CareerDomainFocus:
        del db, user, blockers, commitments
        raw_roles = safe_identity.preferences.get("target_roles")
        target_roles = (
            [str(r).strip() for r in raw_roles if str(r).strip()]
            if isinstance(raw_roles, list)
            else []
        )
        creds: list[str] = []
        for m in ctx.relevant_memories:
            low = f"{m.title} {m.content}".lower()
            if any(tok in low for tok in ("certif", "credential", "license")):
                creds.append(m.title)
        for graph in dep_graphs:
            for ms in graph.milestones:
                if ms.status == "completed" and any(
                    tok in ms.title.lower() for tok in ("certif", "credential", "license")
                ):
                    creds.append(ms.title)

        return CareerDomainFocus(
            target_roles=target_roles,
            skills=list(safe_identity.skills),
            certifications_and_credentials=creds,
            career_projects=[p.name for p in ctx.associated_projects],
            identified_skill_gaps=ai_gaps,
        )


class LearningIntelligenceService(_BaseDomainIntelligenceService):
    """Learning domain intelligence distinguishing task completion from subject mastery."""

    domain: PrimaryDomain = "learning"

    def _build_domain_focus(
        self,
        db: Session,
        *,
        user: User,
        ctx: PersonalContextResponse,
        safe_identity: UnifiedIdentityContext,
        dep_graphs: list[MilestoneDependencyGraphResponse],
        blockers: list[DomainBlockerItem],
        commitments: list[DomainCommitmentItem],
        ai_gaps: list[DomainObservation],
    ) -> LearningDomainFocus:
        del db, user, safe_identity, blockers
        subjects = [g.title for g in ctx.active_goals] + [
            p.name for p in ctx.associated_projects
        ]
        assessments = [
            c
            for c in commitments
            if c.due_or_target_date is not None
            or any(
                tok in c.title.lower()
                for tok in ("exam", "assessment", "quiz", "course", "study")
            )
        ]
        evidence_backed = sum(
            1
            for graph in dep_graphs
            for ms in graph.milestones
            if ms.status == "completed" and ms.evidence_status == "verified"
        )
        return LearningDomainFocus(
            active_subjects_and_courses=subjects,
            assessments_and_deadlines=assessments,
            evidence_backed_milestones=evidence_backed,
            identified_knowledge_gaps=ai_gaps,
        )


class ProjectsIntelligenceService(_BaseDomainIntelligenceService):
    """Projects domain intelligence reusing Project, ProjectContext, and ProjectDecision."""

    domain: PrimaryDomain = "projects"

    def _build_domain_focus(
        self,
        db: Session,
        *,
        user: User,
        ctx: PersonalContextResponse,
        safe_identity: UnifiedIdentityContext,
        dep_graphs: list[MilestoneDependencyGraphResponse],
        blockers: list[DomainBlockerItem],
        commitments: list[DomainCommitmentItem],
        ai_gaps: list[DomainObservation],
    ) -> ProjectsDomainFocus:
        del safe_identity, dep_graphs, commitments, ai_gaps
        proj_ids = [p.id for p in ctx.associated_projects]
        refs: list[str] = []
        extra_blockers = 0
        if proj_ids:
            pc_rows = list(
                db.scalars(
                    select(ProjectContext).where(
                        ProjectContext.user_id == user.id,
                        ProjectContext.project_id.in_(proj_ids),
                    )
                ).all()
            )
            for pc in pc_rows:
                extra_blockers += len(pc.current_blockers_json or [])
                for tech in pc.technology_stack_json or []:
                    if isinstance(tech, str) and tech.strip():
                        refs.append(tech.strip())
        for m in ctx.relevant_memories:
            if any(tok in m.content.lower() for tok in ("http://", "https://", "github.com")):
                refs.append(m.title)

        return ProjectsDomainFocus(
            project_count=len(ctx.associated_projects),
            technical_decisions_count=len(ctx.relevant_decisions),
            repository_and_resource_refs=refs[:20],
            active_blockers_count=len(blockers) + extra_blockers,
        )


class PersonalIntelligenceService(_BaseDomainIntelligenceService):
    """Personal domain intelligence enforcing strict privacy boundaries."""

    domain: PrimaryDomain = "personal"

    def _build_domain_focus(
        self,
        db: Session,
        *,
        user: User,
        ctx: PersonalContextResponse,
        safe_identity: UnifiedIdentityContext,
        dep_graphs: list[MilestoneDependencyGraphResponse],
        blockers: list[DomainBlockerItem],
        commitments: list[DomainCommitmentItem],
        ai_gaps: list[DomainObservation],
    ) -> PersonalDomainFocus:
        del db, user, ctx, dep_graphs, blockers, ai_gaps
        return PersonalDomainFocus(
            preferences_and_constraints={
                "preferences": safe_identity.preferences,
                "constraints": safe_identity.constraints,
            },
            routines_and_commitments_count=len(commitments),
        )


_DOMAIN_SERVICES: dict[PrimaryDomain, _BaseDomainIntelligenceService] = {
    "career": CareerIntelligenceService(),
    "learning": LearningIntelligenceService(),
    "projects": ProjectsIntelligenceService(),
    "personal": PersonalIntelligenceService(),
}


def get_domain_service(domain: PrimaryDomain) -> _BaseDomainIntelligenceService:
    """Return the concrete DomainIntelligenceService for a validated PrimaryDomain."""
    return _DOMAIN_SERVICES[domain]


def list_domains_overview(
    db: Session,
    *,
    user: User,
    max_items: int = 10,
) -> DomainListResponse:
    """Return bounded summaries for all 4 domains plus explicit unclassified counts."""
    unified_ctx = build_personal_context(
        db,
        user=user,
        options=PersonalContextOptions(scope="unified", max_items=max_items),
    )
    unclassified = next(
        (s for s in unified_ctx.domain_summaries if s.domain == "unclassified"),
        DomainContextSummary(domain="unclassified"),
    )
    summaries = [
        _DOMAIN_SERVICES[dom].build_summary(db, user=user, max_items=max_items).summary
        for dom in PRIMARY_DOMAINS
    ]
    return DomainListResponse(
        generated_at=datetime.now(UTC),
        domains=summaries,
        unclassified_counts=unclassified,
    )
