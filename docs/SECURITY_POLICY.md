# Security Policy and Threat Model

## 1. Security objectives
Confidentiality, integrity, availability, least privilege, user control, traceability and safe recovery.

## 2. Assets
Identity/profile data, goals, project files, email/calendar data if connected, OAuth tokens, local workspace, generated artifacts, audit log, model prompts and workflow state.

## 3. Threats and controls
### Prompt injection via web/files/email
Control: label retrieved content untrusted; isolate instructions from data; tool policy external to model; adversarial tests.

### Excessive agent authority
Control: narrow tool scopes; deterministic policy; no self-granting permissions; approval gates.

### Local machine compromise through tool execution
Control: local worker capability allowlist; workspace path confinement; command allowlist; process/container isolation; no administrator privileges; resource/time limits.

### Credential leakage
Control: OS/managed secret store; short-lived tokens; redact logs; never place secrets in prompts or memory; rotate/revoke.

### Cross-boundary remote execution
Control: signed jobs, mutual authentication, nonce/expiry, scoped capability token, outbound-only local worker connection, replay protection.

### Data exfiltration
Control: egress allowlist; per-tool destinations; data minimization; approval for external transmission; redact sensitive content.

### Replay/duplicate side effects
Control: idempotency keys; action ledger; exact payload hash; expiry and nonce.

### Malicious or compromised dependency
Control: lockfiles, dependency scanning, pinned versions, minimal packages, reproducible builds and review.

### Unauthorized dashboard access
Control: strong authentication, secure sessions, CSRF protections, rate limits, secure headers and audit.

## 4. Mandatory controls
- Deny by default.
- Least privilege per tool and per job.
- Separate user identity, agent identity and worker identity.
- Encryption in transit and at rest.
- Secret redaction in logs and telemetry.
- Input/output schema validation.
- Rate, token, time and cost limits.
- Audit every policy decision and side effect.
- Fail closed for write actions when policy cannot be evaluated.
- Explicit user revocation.
- Backup and recovery test.

## 5. Sensitive/high-impact categories
Financial transactions, investments, legal commitments, medical decisions, employment acceptance/resignation, public posting, external messaging, purchases, account/security changes, deletion and sharing of private data require human approval. Some categories should remain recommendation-only in v1.

## 6. Local worker rules
- User selects allowed workspace directories.
- Resolve real paths and reject traversal/symlink escapes.
- Read/write operations must be scoped to a job and directory.
- No arbitrary shell by default.
- If command execution is enabled later: allowlisted binaries, argument validation, isolated working directory, restricted environment, network disabled unless required, CPU/memory/time limits, output capture and explicit approval for destructive commands.
- Never expose a general remote terminal endpoint.

## 7. Incident response
1. Stop affected worker and revoke its capability tokens.
2. Preserve relevant audit evidence.
3. Identify impacted data/actions.
4. Notify user with known facts and uncertainty.
5. Rotate credentials and patch root cause.
6. Restore from known-good state if needed.
7. Record incident and add regression tests.

## 8. Security release gate
No autonomous write capability ships until permission bypass, prompt injection, path traversal, replay, token leakage and revocation tests pass.

## 9. Phase 1 Authentication & Security Assumptions
- **Password hashing:** Argon2id via `argon2-cffi`.
- **Sessions:** Cryptographically random tokens (`secrets.token_urlsafe(32)`) stored only as SHA-256 hashes in `user_sessions`, delivered via `HttpOnly`, `SameSite=Lax` cookies (`Secure` enabled by default in `pilot`/`production`).
- **CSRF protection:** Session-bound CSRF token verified via `X-CSRF-Token` header on all state-changing authenticated requests (`POST`, `PATCH`, `PUT`, `DELETE`).
- **Single-user bootstrap:** No public registration; bootstrap succeeds only when `users` is empty and `BOOTSTRAP_ENABLED=true` (optionally gated by `BOOTSTRAP_SECRET` or local CLI `python -m app.cli bootstrap`).
- **Rate limiting:** In-memory sliding-window rate limiter on `/api/v1/auth/login` (default 5 failed attempts per 60s per client IP). Limitation: in-memory state resets on process restart and assumes single-process deployment in v1; move to PostgreSQL/Redis if multi-worker API scaling is introduced.
- **Extensible auth:** `AuthBackend` protocol in `app/core/security.py` allows future OAuth/OIDC integration without modifying API route handlers.

## 10. Phase 2 Orchestration & Execution Security Controls
- **Untrusted model outputs:** All agent outputs validate against `extra="forbid"` Pydantic schemas; malformed JSON or extra fields raise `MalformedModelOutputError` and fail the workflow without executing anything.
- **Plan validation:** `validate_proposed_plan()` rejects unknown capabilities, unsupported tools, invalid risk classes, `> 12` steps, and dependency cycles (Kahn's algorithm) before any step can be scheduled.
- **Deterministic policy outside LLM:** `evaluate_step_policy()` ignores model claims and enforces `ALLOW` / `REQUIRE_APPROVAL` / `DENY` (fail-closed).
- **Executor isolation:** Only registered mock tools run in Phase 2 (`research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`), gated by `RUNNING` state, `ALLOW` policy, timeout, and `ExecutionRecord` idempotency.
- **Verification gate:** Workflows cannot transition to `SUCCEEDED` unless a DB completeness check confirms `plan.validation_status == "valid"` and every `PlanStep` has both `ExecutionRecord(status="succeeded")` and `VerificationRecord(status="passed")`.
- **Optimistic concurrency:** `transition_workflow()` enforces atomic CAS on `workflows.state_version`.
