# Phase 6D.3 Stage 3 — Application integration

Approved proposals display batch and item status, verification outcomes, and
evidence submission state in the Planning page. Users can prepare a batch,
run a bounded chunk, cancel a batch, create a retry batch, resolve step
approval requests, submit verified milestone evidence, and resolve uncertain
outcomes using existing evidence.

The API provides `GET /api/v1/planning/proposals/{proposal_id}/executions`
with `limit` and `offset` parameters, and
`GET /api/v1/planning/executions/{batch_id}` for a single batch.
The history panel loads 20 batches at a time.

Command endpoints are under `/api/v1/planning` and cover proposal execution
preparation, batch run and cancellation, item retry, approval decisions,
uncertain-outcome resolution, and evidence reconciliation.

Reconciliation submits evidence for linked milestones for review. It leaves
milestone and task completion to their existing workflows. Repeated submission
does not duplicate evidence. Items without linked milestones are skipped.

## Verification

- Focused Phase 6D.3 backend tests passed (18).
- Ruff on changed backend files and Mypy passed.
- Frontend typecheck, 25 Vitest tests, and the production build passed.
- PostgreSQL execution integration suite passed (9 tests), including the new
  evidence reconciliation case. The test suite uses the dedicated `paios_test`
  database.

## Remaining integration

Broader end-to-end validation and the full repository test suite remain
outstanding. The execution preview endpoint described in the design has not
been implemented.
