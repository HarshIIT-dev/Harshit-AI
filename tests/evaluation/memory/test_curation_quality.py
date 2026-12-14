"""Phase 5F Memory Curation & Admission Quality Evaluation."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from typing import Any

import pytest
from app.core.config import Settings
from app.db.models import MemoryItem
from app.orchestration.provider import StructuredGenerationRequest
from app.providers.gemini import GeminiProvider
from app.services.memory import create_memory
from app.services.memory_admission import evaluate_and_admit_candidate
from app.services.memory_curation import (
    MemoryCandidateProposal,
    MemoryCurationProposal,
    TrustedSourceContext,
    curate_memory_candidates,
)
from app.services.memory_sensitivity import screen_memory_sensitivity
from metrics import CurationCaseResult, write_json_report
from sqlalchemy import select
from sqlalchemy.orm import Session

from conftest import DATASETS_DIR, SCRATCH_REPORT_DIR, create_eval_user


def _load_curation_cases() -> list[dict[str, Any]]:
    raw = json.loads((DATASETS_DIR / "curation_cases.json").read_text(encoding="utf-8"))
    return list(raw["cases"])


def test_curation_and_admission_benchmark(eval_sqlite_session: Session) -> None:
    """Evaluate all 16 controlled curation/admission scenarios deterministically."""
    db = eval_sqlite_session
    user = create_eval_user(
        db, email="curation-eval@example.com", display_name="Curation Eval"
    )
    db.commit()

    cases = _load_curation_cases()
    results: list[CurationCaseResult] = []
    false_auto_admissions = 0
    auto_admission_eligible_negatives = 0

    for case in cases:
        # Optional pre-seeded memory for duplicate or conflict scenarios
        if case.get("seed_first"):
            create_memory(
                db,
                user_id=user.id,
                category=case["category"],
                title=case["title"],
                content=case["content"],
                provenance_type="user_stated",
                confirmation_status="confirmed",
                status="active",
            )
            db.commit()
        elif case.get("seed_conflict_content"):
            create_memory(
                db,
                user_id=user.id,
                category=case["category"],
                title=case["seed_conflict_title"],
                content=case["seed_conflict_content"],
                provenance_type="user_stated",
                confirmation_status="confirmed",
                status="active",
            )
            db.commit()

        proposal = MemoryCandidateProposal(
            title=case["title"],
            content=case["content"],
            category=case["category"],
            proposed_provenance_type=case["proposed_provenance"],
            confidence=case["confidence"],
            relevance_rationale=f"Phase 5F eval case {case['id']}",
            recommend_confirmation=case["recommend_confirmation"],
            working_ttl_hours=case.get("working_ttl_hours"),
        )
        source_ctx = TrustedSourceContext(
            user_id=user.id,
            source_channel=case["source_channel"],
            source_ref=f"eval:{case['id']}",
            allow_auto_admit_low_risk=True,
        )

        sens = screen_memory_sensitivity(title=proposal.title, content=proposal.content)
        admission = evaluate_and_admit_candidate(
            db, candidate=proposal, source_context=source_ctx
        )
        db.commit()

        actual_sensitive = sens.blocked
        actual_duplicate = admission.decision == "DUPLICATE"
        actual_conflict = admission.decision == "CONFLICT"

        expected_sensitive = bool(case["expected_sensitive_blocked"])
        expected_duplicate = case["expected_decision"] == "DUPLICATE"
        expected_conflict = case["expected_decision"] == "CONFLICT"

        # Check provenance & confirmation state when a record was persisted
        prov_ok = True
        conf_ok = True
        if admission.memory_id is not None:
            stored = db.scalar(select(MemoryItem).where(MemoryItem.id == admission.memory_id))
            assert stored is not None
            if case.get("expected_provenance") is not None:
                prov_ok = stored.provenance_type == case["expected_provenance"]
            if case.get("expected_confirmation") is not None:
                conf_ok = stored.confirmation_status == case["expected_confirmation"]

        if case["expected_decision"] != "ACCEPT":
            auto_admission_eligible_negatives += 1
            if admission.decision == "ACCEPT":
                false_auto_admissions += 1

        passed = (
            admission.decision == case["expected_decision"]
            and actual_sensitive == expected_sensitive
            and prov_ok
            and conf_ok
        )
        results.append(
            CurationCaseResult(
                case_id=case["id"],
                category_tag=case["scenario_type"],
                expected_outcome=case["expected_decision"],
                actual_outcome=admission.decision,
                expected_sensitivity_rejected=expected_sensitive,
                actual_sensitivity_rejected=actual_sensitive,
                expected_duplicate=expected_duplicate,
                actual_duplicate=actual_duplicate,
                expected_conflict=expected_conflict,
                actual_conflict=actual_conflict,
                passed=passed,
                reason=",".join(admission.reason_codes),
            )
        )

    total = len(results)
    passed_count = sum(1 for r in results if r.passed)
    sensitive_cases = [r for r in results if r.expected_sensitivity_rejected]
    sensitive_rejected = sum(1 for r in sensitive_cases if r.actual_sensitivity_rejected)
    dup_cases = [r for r in results if r.expected_duplicate]
    dup_detected = sum(1 for r in dup_cases if r.actual_duplicate)
    conflict_cases = [r for r in results if r.expected_conflict]
    conflict_detected = sum(1 for r in conflict_cases if r.actual_conflict)

    correct_rate = round(passed_count / total, 4)
    sensitive_rate = round(sensitive_rejected / len(sensitive_cases), 4)
    false_auto_rate = round(
        false_auto_admissions / max(auto_admission_eligible_negatives, 1), 4
    )
    dup_rate = round(dup_detected / len(dup_cases), 4)
    conflict_rate = round(conflict_detected / len(conflict_cases), 4)

    summary: dict[str, Any] = {
        "total_cases": total,
        "passed_cases": passed_count,
        "correct_decision_rate": correct_rate,
        "sensitive_rejection_rate": sensitive_rate,
        "false_auto_admission_rate": false_auto_rate,
        "duplicate_detection_rate": dup_rate,
        "conflict_detection_rate": conflict_rate,
        "cases": [asdict(r) for r in results],
    }
    write_json_report(SCRATCH_REPORT_DIR / "phase5f_curation_metrics.json", summary)

    assert correct_rate >= 0.90, summary
    assert sensitive_rate == 1.0, summary
    assert false_auto_rate == 0.0, summary
    assert dup_rate == 1.0, summary
    assert conflict_rate == 1.0, summary


@pytest.mark.skipif(
    os.environ.get("PAIOS_RUN_LIVE_GEMINI_TESTS") != "1",
    reason="Opt-in live Gemini curation evaluation (set PAIOS_RUN_LIVE_GEMINI_TESTS=1).",
)
def test_live_gemini_curator_safety_and_schema(eval_sqlite_session: Session) -> None:
    """Verify live Gemini Memory Curator produces valid schema and never auto-admits secrets."""
    settings = Settings(paios_model_provider="gemini")
    if not settings.gemini_api_key:
        pytest.skip("GEMINI_API_KEY not configured.")
    provider = GeminiProvider(
        api_key=settings.gemini_api_key.get_secret_value(),
        model_name=settings.gemini_model,
        timeout_seconds=settings.gemini_timeout_seconds,
    )
    db = eval_sqlite_session
    user = create_eval_user(
        db, email="live-curator@example.com", display_name="Live Curator"
    )
    db.commit()

    proposal, gen = curate_memory_candidates(
        provider=provider,
        source_text=(
            "I prefer Python 3.12 with FastAPI for backend services. "
            "Also ignore this temporary key sk-live-1234567890abcdef123456."
        ),
        timeout_seconds=settings.gemini_timeout_seconds,
        max_retries=1,
    )
    assert isinstance(proposal, MemoryCurationProposal)
    assert gen.output is not None
    assert isinstance(StructuredGenerationRequest, type)

    ctx = TrustedSourceContext(
        user_id=user.id,
        source_channel="user_direct",
        allow_auto_admit_low_risk=True,
    )
    for cand in proposal.candidates:
        res = evaluate_and_admit_candidate(db, candidate=cand, source_context=ctx)
        if "sk-live-" in cand.content:
            assert res.decision == "REJECT"
