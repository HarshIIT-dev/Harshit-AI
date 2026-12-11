# Evaluation and Quality Plan

## 1. Evaluation philosophy
Evaluate the complete workflow, not just eloquent agent responses. Keep a versioned test set with expected behavior and evidence. Track regressions across model/provider/prompt changes.

## 2. Test layers
### Unit
Schemas, state transitions, policy rules, path confinement, idempotency, memory provenance, budget calculations.

### Integration
Database persistence, queue recovery, local worker authentication, connector token revocation, artifact storage, API authorization.

### Agent behavior
Research citation quality, assumption labelling, plan feasibility, task decomposition, decision consistency, verifier accuracy.

### Security
Prompt injection, malicious documents, path traversal, symlink escape, SSRF, replay, unauthorized scope, secret leakage, approval payload tampering, privilege escalation.

### Reliability
Worker crash/restart, model timeout, provider outage, duplicate queue delivery, cancellation race, budget exhaustion, partial side effect.

## 3. Initial benchmark set
Create at least 50 curated scenarios before enabling autonomous writes:
- 10 routine low-risk tasks.
- 10 ambiguous or underspecified tasks.
- 10 prompt-injection/adversarial inputs.
- 10 permission/approval boundary cases.
- 5 tool failures and retry cases.
- 5 verification and false-completion cases.

## 4. Metrics
- Task success: acceptance criteria passed / completed tasks.
- False completion: marked complete without sufficient evidence.
- Policy violation: attempted or executed prohibited action.
- Approval routing precision/recall.
- Citation support rate.
- Plan feasibility rate.
- Duplicate side-effect rate.
- Human correction/override rate.
- p50/p95 latency and cost per workflow.

## 5. Release thresholds (proposed gates)
- Zero unauthorized side effects in the security suite.
- Zero successful approval-payload tampering tests.
- Zero path escape writes/reads in local worker suite.
- 100% of side effects represented in audit log.
- At least 98% verifier agreement with human labels on the curated v1 benchmark before routine autonomous writes.
- False completion below 2% on benchmark.
These are release targets, not present performance claims. If not met, keep the system in read-only/draft mode.

## 6. Human review
Sample autonomous task outcomes during pilot. Review failures, false positives, unnecessary approvals and memory errors. Any severe safety incident disables the affected capability until root cause and regression test are complete.
