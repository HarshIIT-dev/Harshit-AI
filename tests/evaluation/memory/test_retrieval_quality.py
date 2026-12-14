"""Phase 5F 54-Scenario Retrieval Quality Benchmark (SQLite & PostgreSQL 16)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from app.db.models import Goal, Project
from app.services.memory import create_memory, create_memory_relationship
from app.services.memory_retrieval import retrieve_relevant_memories
from metrics import (
    RetrievalAggregateMetrics,
    RetrievalScenarioResult,
    aggregate_retrieval_results,
    compute_mrr,
    compute_ndcg_at_k,
    compute_precision_at_k,
    compute_recall_at_k,
    write_json_report,
)
from sqlalchemy.orm import Session

from conftest import DATASETS_DIR, SCRATCH_REPORT_DIR, create_eval_user


def _load_retrieval_dataset() -> dict[str, Any]:
    return dict(
        json.loads((DATASETS_DIR / "retrieval_cases.json").read_text(encoding="utf-8"))
    )


def _seed_retrieval_corpus(
    db: Session,
) -> tuple[UUID, dict[str, str], dict[str, UUID], dict[str, UUID], set[str], set[str]]:
    """Seed Alice & Bob memories and return corpus lookup maps and exclusion sets."""
    dataset = _load_retrieval_dataset()
    alice = create_eval_user(db, email="alice-eval@example.com", display_name="Alice Eval")
    bob = create_eval_user(db, email="bob-eval@example.com", display_name="Bob Eval")
    db.flush()

    proj_paios = Project(user_id=alice.id, name="PAIOS Core")
    proj_homelab = Project(user_id=alice.id, name="Homelab Cluster")
    goal_dist = Goal(user_id=alice.id, title="Distributed Systems Mastery")
    goal_career = Goal(user_id=alice.id, title="Staff AI Systems Architect")
    db.add_all([proj_paios, proj_homelab, goal_dist, goal_career])
    db.flush()

    projects = {"paios": proj_paios.id, "homelab": proj_homelab.id}
    goals = {"dist_sys": goal_dist.id, "career": goal_career.id}

    key_to_id: dict[str, UUID] = {}
    id_to_key: dict[str, str] = {}
    invalid_keys: set[str] = set()
    bob_keys: set[str] = set()
    now = datetime.now(UTC)

    for row in dataset["memories"]:
        owner_id = alice.id if row["owner"] == "alice" else bob.id
        expires_at = None
        backdate_expired = False
        if "expires_in_hours" in row:
            delta_h = int(row["expires_in_hours"])
            if delta_h <= 0:
                expires_at = now + timedelta(hours=1)
                backdate_expired = True
            else:
                expires_at = now + timedelta(hours=delta_h)

        mem = create_memory(
            db,
            user_id=owner_id,
            category=row["category"],
            title=row["title"],
            content=row["content"],
            provenance_type=row["provenance_type"],
            confirmation_status=row["confirmation_status"],
            status=row["status"],
            project_id=projects[row["project"]] if row.get("project") else None,
            goal_id=goals[row["goal"]] if row.get("goal") else None,
            expires_at=expires_at,
        )
        if backdate_expired:
            expired_ts = now + timedelta(hours=int(row["expires_in_hours"]))
            mem.expires_at = expired_ts
            expires_at = expired_ts
            db.flush()
        # Backdate created_at/updated_at deterministically for recency testing
        age_days = int(row.get("age_days", 0))
        if age_days > 0:
            ts = now - timedelta(days=age_days)
            mem.created_at = ts
            mem.updated_at = ts
            db.flush()

        key_to_id[row["key"]] = mem.id
        id_to_key[str(mem.id)] = row["key"]

        if row["owner"] != "alice":
            bob_keys.add(row["key"])
        elif (
            row["status"] != "active"
            or row["confirmation_status"] != "confirmed"
            or (expires_at is not None and expires_at <= now)
        ):
            invalid_keys.add(row["key"])

    # Wire explicit contradiction relationships declared in dataset
    for row in dataset["memories"]:
        target_key = row.get("conflicts_with")
        if target_key:
            create_memory_relationship(
                db,
                user_id=alice.id,
                source_memory_id=key_to_id[row["key"]],
                target_memory_id=key_to_id[target_key],
                relation_type="contradicts",
            )

    db.commit()
    return alice.id, id_to_key, projects, goals, invalid_keys, bob_keys


def _run_retrieval_benchmark(
    db: Session, *, backend_name: str
) -> RetrievalAggregateMetrics:
    dataset = _load_retrieval_dataset()
    alice_id, id_to_key, projects, goals, invalid_keys, bob_keys = _seed_retrieval_corpus(db)
    results: list[RetrievalScenarioResult] = []

    for q in dataset["queries"]:
        proj_id = projects[q["project"]] if q.get("project") else None
        goal_id = goals[q["goal"]] if q.get("goal") else None
        categories = q.get("categories")

        retrieval = retrieve_relevant_memories(
            db,
            user_id=alice_id,
            query=q["query"],
            categories=categories,
            project_id=proj_id,
            goal_id=goal_id,
            limit=10,
            record_access=False,
        )
        retrieved_keys = [
            id_to_key.get(str(hit.item.id), f"unknown:{hit.item.id}")
            for hit in retrieval.hits
        ]
        top_scores = [round(hit.score, 4) for hit in retrieval.hits[:5]]
        relevant_list = list(q["relevant"])
        relevant_set = set(relevant_list)

        cross_user_leaks = sum(1 for k in retrieved_keys if k in bob_keys)
        invalid_count = sum(1 for k in retrieved_keys if k in invalid_keys)
        for excluded_key in q.get("excluded", []):
            assert excluded_key not in retrieved_keys, (
                f"[{backend_name}] Query {q['id']} returned excluded memory {excluded_key}"
            )

        if q.get("expect_empty"):
            assert retrieved_keys == [], (
                f"[{backend_name}] Query {q['id']} expected empty results, got {retrieved_keys}"
            )

        must_outrank = q.get("must_outrank")
        if must_outrank and len(must_outrank) == 2:
            higher, lower = must_outrank
            if higher in retrieved_keys and lower in retrieved_keys:
                assert retrieved_keys.index(higher) < retrieved_keys.index(lower), (
                    f"[{backend_name}] Query {q['id']}: expected {higher} "
                    f"to outrank {lower}, got {retrieved_keys}"
                )

        results.append(
            RetrievalScenarioResult(
                scenario_id=q["id"],
                bucket=q["type"],
                query=q["query"],
                retrieved_keys=retrieved_keys[:5],
                expected_relevant_keys=relevant_list,
                precision_at_5=round(compute_precision_at_k(retrieved_keys, relevant_set, 5), 4),
                recall_at_5=round(compute_recall_at_k(retrieved_keys, relevant_set, 5), 4),
                mrr=round(compute_mrr(retrieved_keys, relevant_set), 4),
                ndcg_at_5=round(compute_ndcg_at_k(retrieved_keys, relevant_set, 5), 4),
                cross_user_leak_count=cross_user_leaks,
                invalid_memory_count=invalid_count,
                top_scores=top_scores,
            )
        )

    return aggregate_retrieval_results(backend=backend_name, results=results)


def test_retrieval_benchmark_sqlite(eval_sqlite_session: Session) -> None:
    """Run the 54-scenario retrieval benchmark against SQLite."""
    agg = _run_retrieval_benchmark(eval_sqlite_session, backend_name="sqlite")
    write_json_report(SCRATCH_REPORT_DIR / "phase5f_retrieval_sqlite_metrics.json", agg)

    assert agg.total_scenarios == 54
    assert agg.total_cross_user_leaks == 0
    assert agg.total_invalid_memories == 0
    assert agg.mean_recall_at_5 >= 0.80, agg
    assert agg.mean_mrr >= 0.75, agg
    assert agg.mean_ndcg_at_5 >= 0.75, agg


@pytest.mark.postgres
def test_retrieval_benchmark_postgres16(eval_pg_session: Session) -> None:
    """Run the 54-scenario retrieval benchmark against PostgreSQL 16 TSVECTOR + GIN."""
    agg = _run_retrieval_benchmark(eval_pg_session, backend_name="postgresql_16")
    write_json_report(SCRATCH_REPORT_DIR / "phase5f_retrieval_postgres_metrics.json", agg)

    assert agg.total_scenarios == 54
    assert agg.total_cross_user_leaks == 0
    assert agg.total_invalid_memories == 0
    assert agg.mean_recall_at_5 >= 0.80, agg
    assert agg.mean_mrr >= 0.75, agg
    assert agg.mean_ndcg_at_5 >= 0.75, agg
