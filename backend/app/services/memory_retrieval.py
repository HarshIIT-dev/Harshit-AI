"""Owner-scoped Phase 5D lexical memory retrieval and deterministic ranking."""

from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import literal_column, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from app.core.logging import correlation_id_ctx
from app.db.models import Goal, MemoryAccessLog, MemoryItem, MemoryRelationship, Project
from app.services.audit import record_audit_event
from app.services.memory import MemoryNotFoundError

SUPPORTED_RETRIEVAL_CATEGORIES: frozenset[str] = frozenset(
    {"semantic", "episodic", "procedural", "project", "goal", "working"}
)

PROVENANCE_TRUST_WEIGHTS: dict[str, float] = {
    "user_stated": 1.0,
    "user_confirmed": 0.95,
    "document_derived": 0.70,
    "workflow_derived": 0.65,
    "external_import": 0.50,
    "ai_inferred": 0.35,
}

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
_STOP_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "this",
        "that",
        "from",
        "your",
        "into",
        "about",
        "have",
        "will",
        "are",
        "was",
        "were",
    }
)


@dataclass(frozen=True)
class RankedMemoryHit:
    """A retrieved, owner-scoped memory item with normalized ranking breakdown."""

    item: MemoryItem
    score: float
    fts_rank: float
    scope_boost: float
    trust_weight: float
    recency_decay: float
    has_conflict: bool = False
    conflicting_memory_ids: list[uuid.UUID] = field(default_factory=list)


@dataclass(frozen=True)
class MemoryRetrievalResult:
    """Structured output of a retrieval query (including safe counts and outcome)."""

    hits: list[RankedMemoryHit]
    considered_count: int
    outcome: str
    reason: str | None = None


def extract_query_tokens(query: str) -> list[str]:
    """Extract normalized alphanumeric search tokens (up to 12) safely."""
    seen: set[str] = set()
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(query.lower()):
        if raw in _STOP_WORDS or raw in seen:
            continue
        seen.add(raw)
        tokens.append(raw)
        if len(tokens) >= 12:
            break
    return tokens


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _compute_recency_decay(updated_at: datetime, now: datetime) -> float:
    age_days = max(0.0, (now - _as_utc(updated_at)).total_seconds() / 86400.0)
    return max(0.0, min(1.0, math.exp(-0.02 * age_days)))


def _validate_scope_ownership(
    db: Session,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
    goal_id: uuid.UUID | None,
) -> None:
    if project_id is not None:
        owned_proj = db.scalar(
            select(Project.id).where(Project.id == project_id, Project.user_id == user_id)
        )
        if owned_proj is None:
            raise MemoryNotFoundError("Project not found for authenticated user.")
    if goal_id is not None:
        owned_goal = db.scalar(
            select(Goal.id).where(Goal.id == goal_id, Goal.user_id == user_id)
        )
        if owned_goal is None:
            raise MemoryNotFoundError("Goal not found for authenticated user.")


def retrieve_relevant_memories(
    db: Session,
    *,
    user_id: uuid.UUID,
    query: str,
    categories: list[str] | None = None,
    project_id: uuid.UUID | None = None,
    goal_id: uuid.UUID | None = None,
    workflow_id: uuid.UUID | None = None,
    domain_goal_ids: list[uuid.UUID] | None = None,
    domain_project_ids: list[uuid.UUID] | None = None,
    include_project_category: bool = False,
    enforce_domain_filter: bool = False,
    limit: int = 25,
    record_access: bool = True,
) -> MemoryRetrievalResult:
    """Retrieve owner-scoped, non-expired, active confirmed memories using lexical ranking.

    On PostgreSQL 16, uses generated TSVECTOR + GIN index with parameterized to_tsquery.
    On SQLite (unit tests), uses parameterized token-overlap lexical scoring.
    """
    _validate_scope_ownership(db, user_id=user_id, project_id=project_id, goal_id=goal_id)

    active_categories = list(
        SUPPORTED_RETRIEVAL_CATEGORIES
        if categories is None
        else [c for c in categories if c in SUPPORTED_RETRIEVAL_CATEGORIES]
    )
    if not active_categories:
        return MemoryRetrievalResult(
            hits=[], considered_count=0, outcome="EMPTY", reason="NO_VALID_CATEGORIES"
        )

    tokens = extract_query_tokens(query)
    if not tokens and project_id is None and goal_id is None:
        return MemoryRetrievalResult(
            hits=[], considered_count=0, outcome="EMPTY", reason="EMPTY_OR_MALFORMED_QUERY"
        )

    now = datetime.now(UTC)
    capped_limit = min(max(limit, 1), 50)
    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"

    base_filters: list[Any] = [
        MemoryItem.user_id == user_id,
        MemoryItem.status == "active",
        MemoryItem.confirmation_status == "confirmed",
        MemoryItem.category.in_(active_categories),
        (MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now),
    ]
    if enforce_domain_filter:
        domain_clauses: list[Any] = []
        if domain_goal_ids:
            domain_clauses.append(MemoryItem.goal_id.in_(domain_goal_ids))
        if domain_project_ids:
            domain_clauses.append(MemoryItem.project_id.in_(domain_project_ids))
        if include_project_category:
            domain_clauses.append(MemoryItem.category == "project")
        if not domain_clauses:
            return MemoryRetrievalResult(
                hits=[], considered_count=0, outcome="EMPTY", reason="EMPTY_DOMAIN_SCOPE"
            )
        base_filters.append(or_(*domain_clauses))

    candidate_rows: list[tuple[MemoryItem, float]] = []

    if dialect == "postgresql" and tokens:
        ts_expr = " | ".join(tokens)
        ts_query = func.to_tsquery("english", ts_expr)
        search_vec: Any = literal_column("search_vector")
        rank_expr = func.ts_rank_cd(search_vec, ts_query)

        stmt = (
            select(MemoryItem, rank_expr.label("raw_rank"))
            .where(*base_filters)
            .where(search_vec.op("@@")(ts_query))
            .order_by(rank_expr.desc(), MemoryItem.updated_at.desc())
            .limit(capped_limit * 2)
        )
        for row in db.execute(stmt).all():
            item = cast(MemoryItem, row[0])
            r = float(row[1] or 0.0)
            norm_fts = max(0.0, min(1.0, r / (1.0 + r))) if r > 0.0 else 0.0
            candidate_rows.append((item, norm_fts))
    else:
        # SQLite unit-test path or scope-only fallback when query has no tokens
        stmt = (
            select(MemoryItem)
            .where(*base_filters)
            .order_by(MemoryItem.updated_at.desc())
            .limit(200)
        )
        for item in db.scalars(stmt).all():
            if tokens:
                haystack = f"{item.title} {item.content}".lower()
                matched = sum(1 for tok in tokens if tok in haystack)
                if matched == 0 and not (
                    (project_id is not None and item.project_id == project_id)
                    or (goal_id is not None and item.goal_id == goal_id)
                ):
                    continue
                norm_fts = matched / len(tokens)
            else:
                norm_fts = 0.0
            candidate_rows.append((item, norm_fts))

    considered_count = len(candidate_rows)
    if not candidate_rows:
        if record_access:
            _record_retrieval_logs(
                db,
                user_id=user_id,
                workflow_id=workflow_id,
                selected_ids=[],
                considered_count=0,
                outcome="NO_MATCH",
            )
        return MemoryRetrievalResult(
            hits=[], considered_count=0, outcome="NO_MATCH", reason="NO_MATCHING_MEMORIES"
        )

    # Check contradictions involving candidate memories (owner-scoped)
    candidate_ids = [item.id for item, _ in candidate_rows]
    conflict_map: dict[uuid.UUID, list[uuid.UUID]] = {cid: [] for cid in candidate_ids}
    rel_rows = db.scalars(
        select(MemoryRelationship).where(
            MemoryRelationship.user_id == user_id,
            MemoryRelationship.relation_type == "contradicts",
            (MemoryRelationship.source_memory_id.in_(candidate_ids))
            | (MemoryRelationship.target_memory_id.in_(candidate_ids)),
        )
    ).all()
    for rel in rel_rows:
        if rel.source_memory_id in conflict_map:
            conflict_map[rel.source_memory_id].append(rel.target_memory_id)
        if rel.target_memory_id in conflict_map:
            conflict_map[rel.target_memory_id].append(rel.source_memory_id)

    ranked: list[RankedMemoryHit] = []
    for item, fts_rank in candidate_rows:
        scope_boost = (
            1.0
            if (
                (project_id is not None and item.project_id == project_id)
                or (goal_id is not None and item.goal_id == goal_id)
            )
            else 0.0
        )
        trust_weight = PROVENANCE_TRUST_WEIGHTS.get(item.provenance_type, 0.35)
        recency_decay = _compute_recency_decay(item.updated_at, now)

        score = round(
            0.45 * fts_rank + 0.25 * scope_boost + 0.15 * trust_weight + 0.15 * recency_decay,
            6,
        )
        conflicts = conflict_map.get(item.id, [])
        ranked.append(
            RankedMemoryHit(
                item=item,
                score=score,
                fts_rank=round(fts_rank, 6),
                scope_boost=scope_boost,
                trust_weight=trust_weight,
                recency_decay=round(recency_decay, 6),
                has_conflict=bool(conflicts),
                conflicting_memory_ids=conflicts,
            )
        )

    ranked.sort(
        key=lambda h: (h.score, _as_utc(h.item.updated_at), str(h.item.id)),
        reverse=True,
    )
    selected_hits = ranked[:capped_limit]

    if record_access:
        _record_retrieval_logs(
            db,
            user_id=user_id,
            workflow_id=workflow_id,
            selected_ids=[h.item.id for h in selected_hits],
            considered_count=considered_count,
            outcome="OK",
        )

    return MemoryRetrievalResult(
        hits=selected_hits,
        considered_count=considered_count,
        outcome="OK",
    )


def _record_retrieval_logs(
    db: Session,
    *,
    user_id: uuid.UUID,
    workflow_id: uuid.UUID | None,
    selected_ids: list[uuid.UUID],
    considered_count: int,
    outcome: str,
) -> None:
    corr_id = correlation_id_ctx.get()
    if selected_ids:
        for mid in selected_ids:
            db.add(
                MemoryAccessLog(
                    user_id=user_id,
                    memory_id=mid,
                    operation_type="retrieval",
                    correlation_id=corr_id,
                    workflow_id=workflow_id,
                )
            )
    else:
        db.add(
            MemoryAccessLog(
                user_id=user_id,
                memory_id=None,
                operation_type="retrieval",
                correlation_id=corr_id,
                workflow_id=workflow_id,
            )
        )
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.retrieved",
        entity_type="memory_retrieval",
        entity_id=workflow_id,
        metadata={
            "considered_count": considered_count,
            "selected_count": len(selected_ids),
            "outcome": outcome,
        },
    )
    db.flush()
