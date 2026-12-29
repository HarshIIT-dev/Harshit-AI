# Phase 6E.1 — Local planning reports

## Scope

The first Phase 6E slice generates a deterministic Markdown report from a
planning proposal snapshot. The report includes the proposal period, status,
freshness notice, ranked items, estimates, and blocker notes.

## Interfaces

- `app.workers.planning_report.build_planning_report` renders a typed snapshot.
- `GET /api/v1/planning/proposals/{proposal_id}/report` returns the report and
  suggested filename for the current user's proposal.
- The Planning page offers a **Download report** button for the selected plan.
- The local CLI accepts a serialized `PlanningProposalResponse` on stdin and
  writes Markdown to stdout. From `backend`, run
  `python -m app.workers.planning_report < proposal.json > report.md` in a shell
  that supports input redirection.

The generator has no database writes or background execution. The API renders
in process. A separately connected worker and integration with execution
batches remain future work.

## Verification

Worker tests cover deterministic ordering, text formatting, and CLI input.
The frontend suite covers report download. Backend lint and types, frontend
typecheck, tests, and production build were run for this slice.

## Execution reports

The same generator also accepts an execution batch snapshot. The endpoint
`GET /api/v1/planning/executions/{batch_id}/report` returns Markdown with the
batch status, item outcomes, verification results, evidence submission state,
and blocker notes. Each batch in Planning history has a download button.

The local CLI accepts an `ExecutionBatchView` JSON snapshot with `--execution`.
It renders the supplied snapshot without starting or modifying a batch.
