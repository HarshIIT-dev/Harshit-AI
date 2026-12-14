"""Evaluation metrics and machine-readable reporting helpers for Phase 5F."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RetrievalScenarioResult:
    """Measured retrieval outcome for a single evaluation scenario."""

    scenario_id: str
    bucket: str
    query: str
    retrieved_keys: list[str]
    expected_relevant_keys: list[str]
    precision_at_5: float
    recall_at_5: float
    mrr: float
    ndcg_at_5: float
    cross_user_leak_count: int
    invalid_memory_count: int
    top_scores: list[float]


@dataclass(frozen=True)
class RetrievalAggregateMetrics:
    """Aggregated retrieval metrics across an evaluation dataset."""

    backend: str
    total_scenarios: int
    scorable_scenarios: int
    mean_precision_at_5: float
    mean_recall_at_5: float
    mean_mrr: float
    mean_ndcg_at_5: float
    total_cross_user_leaks: int
    total_invalid_memories: int
    per_bucket: dict[str, dict[str, Any]]
    scenarios: list[dict[str, Any]]


@dataclass(frozen=True)
class CurationCaseResult:
    """Measured curation & admission outcome for a single evaluation case."""

    case_id: str
    category_tag: str
    expected_outcome: str
    actual_outcome: str
    expected_sensitivity_rejected: bool
    actual_sensitivity_rejected: bool
    expected_duplicate: bool
    actual_duplicate: bool
    expected_conflict: bool
    actual_conflict: bool
    passed: bool
    reason: str


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def compute_precision_at_k(retrieved: list[str], relevant: set[str], k: int = 5) -> float:
    """Compute Precision@k over the top-k deduplicated retrieved keys."""
    if k <= 0:
        return 0.0
    top_k = _dedupe_preserve_order(retrieved)[:k]
    if not top_k:
        return 0.0
    hits = sum(1 for item in top_k if item in relevant)
    return hits / len(top_k)


def compute_recall_at_k(retrieved: list[str], relevant: set[str], k: int = 5) -> float:
    """Compute Recall@k. Returns 1.0 when relevant is empty and nothing is retrieved."""
    deduped = _dedupe_preserve_order(retrieved)
    if not relevant:
        return 1.0 if not deduped[:k] else 0.0
    top_k = deduped[:k]
    hits = sum(1 for item in top_k if item in relevant)
    return hits / len(relevant)


def compute_mrr(retrieved: list[str], relevant: set[str]) -> float:
    """Compute Mean Reciprocal Rank for a single query."""
    deduped = _dedupe_preserve_order(retrieved)
    if not relevant:
        return 1.0 if not deduped else 0.0
    for rank, key in enumerate(deduped, start=1):
        if key in relevant:
            return 1.0 / rank
    return 0.0


def compute_ndcg_at_k(retrieved: list[str], relevant: set[str], k: int = 5) -> float:
    """Compute binary-relevance nDCG@k."""
    deduped = _dedupe_preserve_order(retrieved)
    if not relevant:
        return 1.0 if not deduped[:k] else 0.0
    top_k = deduped[:k]
    dcg = 0.0
    for idx, key in enumerate(top_k, start=1):
        if key in relevant:
            dcg += 1.0 / math.log2(idx + 1)
    ideal_hits = min(len(relevant), k)
    idcg = sum(1.0 / math.log2(idx + 1) for idx in range(1, ideal_hits + 1))
    if idcg == 0.0:
        return 0.0
    return dcg / idcg


def aggregate_retrieval_results(
    *,
    backend: str,
    results: list[RetrievalScenarioResult],
) -> RetrievalAggregateMetrics:
    """Aggregate per-scenario retrieval metrics and per-bucket breakdowns."""
    total = len(results)
    scorable = [r for r in results if r.expected_relevant_keys]
    denom = len(scorable) if scorable else 1

    per_bucket: dict[str, dict[str, Any]] = {}
    buckets = sorted({r.bucket for r in results})
    for bucket in buckets:
        bucket_rows = [r for r in results if r.bucket == bucket]
        bucket_scorable = [r for r in bucket_rows if r.expected_relevant_keys]
        b_denom = len(bucket_scorable) if bucket_scorable else len(bucket_rows) or 1
        target_rows = bucket_scorable if bucket_scorable else bucket_rows
        per_bucket[bucket] = {
            "count": len(bucket_rows),
            "scorable_count": len(bucket_scorable),
            "mean_precision_at_5": round(
                sum(r.precision_at_5 for r in target_rows) / b_denom, 4
            ),
            "mean_recall_at_5": round(
                sum(r.recall_at_5 for r in target_rows) / b_denom, 4
            ),
            "mean_mrr": round(sum(r.mrr for r in target_rows) / b_denom, 4),
            "mean_ndcg_at_5": round(sum(r.ndcg_at_5 for r in target_rows) / b_denom, 4),
            "cross_user_leaks": sum(r.cross_user_leak_count for r in bucket_rows),
            "invalid_memories": sum(r.invalid_memory_count for r in bucket_rows),
        }

    return RetrievalAggregateMetrics(
        backend=backend,
        total_scenarios=total,
        scorable_scenarios=len(scorable),
        mean_precision_at_5=round(
            sum(r.precision_at_5 for r in scorable) / denom, 4
        ),
        mean_recall_at_5=round(sum(r.recall_at_5 for r in scorable) / denom, 4),
        mean_mrr=round(sum(r.mrr for r in scorable) / denom, 4),
        mean_ndcg_at_5=round(sum(r.ndcg_at_5 for r in scorable) / denom, 4),
        total_cross_user_leaks=sum(r.cross_user_leak_count for r in results),
        total_invalid_memories=sum(r.invalid_memory_count for r in results),
        per_bucket=per_bucket,
        scenarios=[asdict(r) for r in results],
    )


def write_json_report(path: Path, payload: Any) -> None:
    """Write a deterministic JSON report to disk, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    serializable = asdict(payload) if hasattr(payload, "__dataclass_fields__") else payload
    path.write_text(json.dumps(serializable, indent=2, sort_keys=False), encoding="utf-8")
