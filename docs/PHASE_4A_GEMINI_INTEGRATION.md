# PAIOS Phase 4A — Google Gemini API Integration and Safe Agent Reasoning

**Date:** 2026-12-11  
**Status:** Implemented and live-validated against `gemini-3.5-flash-lite` (`google-genai==1.75.0`).

---

## 1. Integration Architecture & SDK Selection
- **SDK:** Official `google-genai` Python SDK (`>=1.0.0,<2.0.0`, tested with `1.75.0`).
- **API Choice (`ADR-008`):** Inspected `client.interactions.create` in `google-genai 1.75.0`, which emits `UserWarning: Interactions usage is experimental and may change in future versions`. Therefore, `GeminiProvider` (`backend/app/providers/gemini.py`) uses the stable GA `client.models.generate_content()` with `GenerateContentConfig(response_mime_type="application/json", response_json_schema=...)` behind the existing `ModelProvider` protocol.
- **Client Lifecycle:** `build_model_provider()` (`backend/app/providers/factory.py`) initializes a single `GeminiProvider` client on FastAPI startup (`app.state.model_provider`) and closes it on `lifespan` shutdown (`provider.close()`).

## 2. Configuration & Credential Security
- Environment variables in `Settings` (`backend/app/core/config.py`) and `.env.example`:
  - `PAIOS_MODEL_PROVIDER=mock` (`mock` | `gemini`; defaults to `mock`, never falls back to `mock` when `gemini` is configured)
  - `GEMINI_API_KEY=` (empty placeholder in `.env.example`; required when `PAIOS_MODEL_PROVIDER=gemini`)
  - `GEMINI_MODEL=gemini-3.5-flash-lite`
  - `GEMINI_TIMEOUT_SECONDS=45`
  - `GEMINI_MAX_RETRIES=2`
  - `GEMINI_TEMPERATURE=0.2`
  - `GEMINI_MAX_OUTPUT_TOKENS=2048`
- **Security:** `GEMINI_API_KEY` is passed explicitly to `genai.Client(api_key=...)`, never exposed to the frontend, never stored in PostgreSQL, and scrubbed from translated provider exceptions.

## 3. Structured Output & Prompt Architecture
- **Prompt Module:** `backend/app/orchestration/prompts.py` defines `ROLE_SYSTEM_PROMPTS` for all 5 agent roles (`orchestrator`, `researcher`, `strategist`, `planner`, `verifier`) and `build_untrusted_user_prompt()`, which frames user requests, context, and tool outputs inside escaped `<untrusted_user_request>`, `<untrusted_context>`, and `<untrusted_tool_output>` delimiters.
- **Validation:** Every Gemini JSON response is validated against the existing `extra="forbid"` Pydantic output schemas, followed by `validate_proposed_plan()`, `evaluate_step_policy()`, human approval (`WAITING_APPROVAL -> READY -> execute`), and `VerificationRecord` gates.

## 4. Error Handling, Retries & Usage Metadata
- **Error Mapping:** `401/403` -> `ProviderAuthError` (non-retryable); `400/404` -> `ProviderConfigError` (non-retryable); `429` -> `ProviderRateLimitError` (retryable); `5xx` -> `RetryableProviderError`; `TimeoutError` -> `ProviderTimeoutError` (retryable); safety blocks -> `ProviderBlockedError`; invalid/empty/truncated JSON -> `MalformedModelOutputError`.
- **Retries:** `run_agent()` performs bounded retries with exponential backoff + jitter on retryable errors only.
- **Metadata (`0005_phase4a_agent_metadata`):** `agent_runs.metadata_json` records `correlation_id`, `latency_ms`, `retry_count`, `response_status`, `validation_passed`, and `timestamp` without storing prompts or hidden reasoning. Real `usage_metadata` counts are recorded when supplied by Gemini (`None` otherwise).

## 5. System Provider Status & Connection Test
- `GET /api/v1/system/provider` and `POST /api/v1/system/provider/test` (`backend/app/api/v1/system.py`) surface configured provider/model status and explicit connection testing in `SettingsPage.tsx` without exposing credentials or creating workflows.

## 6. Commands & Optional Live Smoke Test
```powershell
# Install dependencies (including google-genai)
cd backend
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# Run unit, security, and evaluation tests (mocked transport, no API calls)
.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -v

# Run PostgreSQL 16 integration & concurrency tests
.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -v -m postgres

# Optional manual live Gemini smoke test (requires GEMINI_API_KEY in .env)
$env:PAIOS_RUN_LIVE_GEMINI_TESTS="1"
.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase4a_eval.py -k test_live_gemini_smoke_test -v
```

## 7. Live Validation & Compatibility Audit Results

- **Model Compatibility:** `gemini-2.5-flash` returned `HTTP 404 NOT_FOUND` for new users (with Google's API recommending `models/gemini-3.5-flash-lite`). `gemini-3.8-flash` was listed by `client.models.list()`, but returned an empty test response at `max_output_tokens=16` (likely due to thinking tokens) and intermittent `HTTP 503 UNAVAILABLE` under high demand. Default `GEMINI_MODEL` is set to `gemini-3.5-flash-lite`, and `GeminiProvider.test_connection()` uses `max_output_tokens=128`.
- **SDK Compatibility (`google-genai==1.75.0`):** Retained `client.models.generate_content()` (GA) per `ADR-008`; `client.interactions.create` remains experimental (`UserWarning`).
- **Live Connectivity (`test_live_gemini_smoke_test`):** Passed (`PAIOS_RUN_LIVE_GEMINI_TESTS=1`) against `gemini-3.5-flash-lite` (6.12s).
- **Five-Role Structured Output Validation (`gemini-3.5-flash-lite`):** All 5 roles (`orchestrator`, `researcher`, `strategist`, `planner`, `verifier`) returned `200 OK`, `finish_reason=STOP`, `validation_passed=True`, and real `usage_metadata` token counts (`strategist` recovered on attempt 2 after a transient `503`). Planner produced 2 valid steps with `plan_errors=[]`.
- **Controlled E2E Workflow Test (`POST /api/v1/workflows`):** Created a 2-step `A0`/`A1` mock-tool plan (`workspace.mock_list`, `task.mock_create_or_update`), passed `validate_proposed_plan()`, executed registered mock tools, persisted verification records, and reached `SUCCEEDED`.
- **Known Limitations:**
  - `A2` approval-gated execution was verified via deterministic mock/PostgreSQL suites (`test_phase3a_approvals.py`, `test_pg_workflows_and_e2e.py`), not triggered in the single live `A0`/`A1` E2E run.
  - `Researcher` operates only on explicitly supplied context (no live web search).
  - Execution remains restricted to registered mock tools only (local worker / real connectors belong to later phases).
