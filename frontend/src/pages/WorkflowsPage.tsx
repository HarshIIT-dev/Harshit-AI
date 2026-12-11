import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type {
  ApprovalRequest,
  Goal,
  Plan,
  Workflow,
  WorkflowDetail,
  WorkflowEvent,
} from "../api/types";

const TERMINAL_STATES = new Set(["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED", "BLOCKED"]);

function stateBadgeClass(state: string): string {
  if (state === "SUCCEEDED" || state === "verified" || state === "APPROVED" || state === "CONSUMED") {
    return "badge badge-success";
  }
  if (
    state === "FAILED" ||
    state === "BLOCKED" ||
    state === "failed" ||
    state === "blocked" ||
    state === "REJECTED" ||
    state === "REVOKED" ||
    state === "EXPIRED"
  ) {
    return "badge badge-danger";
  }
  if (
    state === "WAITING_APPROVAL" ||
    state === "awaiting_approval" ||
    state === "PENDING" ||
    state === "READY" ||
    state === "RUNNING"
  ) {
    return "badge badge-warning";
  }
  return "badge";
}

function formatStateLabel(state: string): string {
  switch (state) {
    case "SUCCEEDED":
      return "Verified";
    case "WAITING_APPROVAL":
      return "Awaiting approval";
    case "READY":
      return "Approved, not executed";
    case "RUNNING":
      return "Executing";
    case "FAILED":
      return "Failed";
    case "BLOCKED":
      return "Rejected / Blocked";
    case "EXPIRED":
      return "Expired";
    case "CANCELLED":
      return "Cancelled";
    case "planned":
      return "Proposed";
    case "PENDING":
      return "Awaiting approval";
    case "APPROVED":
      return "Approved, not executed";
    case "REJECTED":
      return "Rejected";
    case "REVOKED":
      return "Revoked";
    case "CONSUMED":
      return "Executed";
    default:
      return state;
  }
}

export function WorkflowsPage() {
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [selected, setSelected] = useState<WorkflowDetail | null>(null);
  const [selectedPlan, setSelectedPlan] = useState<Plan | null>(null);
  const [selectedEvents, setSelectedEvents] = useState<WorkflowEvent[]>([]);
  const [selectedApprovals, setSelectedApprovals] = useState<ApprovalRequest[]>([]);

  const [requestText, setRequestText] = useState("");
  const [goalId, setGoalId] = useState("");
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [executing, setExecuting] = useState(false);
  const [busyApprovalId, setBusyApprovalId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [wfRes, goalRes] = await Promise.all([
        api.listWorkflows({ limit: 25 }),
        api.listGoals({ limit: 100 }),
      ]);
      setWorkflows(wfRes.items);
      setGoals(goalRes.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load workflows.");
    } finally {
      setLoading(false);
    }
  }, []);

  const inspectWorkflow = useCallback(async (workflowId: string) => {
    setError(null);
    try {
      const [detail, events, approvals] = await Promise.all([
        api.getWorkflow(workflowId),
        api.getWorkflowEvents(workflowId),
        api.listWorkflowApprovals(workflowId),
      ]);
      setSelected(detail);
      setSelectedEvents(events);
      setSelectedApprovals(approvals);
      try {
        const plan = await api.getWorkflowPlan(workflowId);
        setSelectedPlan(plan);
      } catch (planErr) {
        if (planErr instanceof ApiError && planErr.status === 404) {
          setSelectedPlan(null);
        } else {
          throw planErr;
        }
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load workflow details.");
    }
  }, []);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const created = await api.submitWorkflow({
        request: requestText,
        goal_id: goalId || null,
      });
      setRequestText("");
      setGoalId("");
      await loadList();
      await inspectWorkflow(created.id);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to submit workflow.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleCancel(workflowId: string) {
    setCancelling(true);
    setError(null);
    try {
      await api.cancelWorkflow(workflowId);
      await loadList();
      await inspectWorkflow(workflowId);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to cancel workflow.");
    } finally {
      setCancelling(false);
    }
  }

  async function handleResolveApproval(
    workflowId: string,
    approvalId: string,
    decision: "approve" | "reject",
  ) {
    setBusyApprovalId(approvalId);
    setError(null);
    try {
      await api.resolveWorkflowApproval(workflowId, approvalId, decision);
      await loadList();
      await inspectWorkflow(workflowId);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to resolve approval.");
    } finally {
      setBusyApprovalId(null);
    }
  }

  async function handleRevokeApproval(workflowId: string, approvalId: string) {
    setBusyApprovalId(approvalId);
    setError(null);
    try {
      await api.revokeWorkflowApproval(workflowId, approvalId);
      await loadList();
      await inspectWorkflow(workflowId);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to revoke approval.");
    } finally {
      setBusyApprovalId(null);
    }
  }

  async function handleExecute(workflowId: string) {
    setExecuting(true);
    setError(null);
    try {
      await api.executeWorkflow(workflowId);
      await loadList();
      await inspectWorkflow(workflowId);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to execute workflow.");
    } finally {
      setExecuting(false);
    }
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Workflows</h1>
          <p className="muted" style={{ margin: "0.25rem 0 0" }}>
            Deterministic orchestration engine (Phase 2 mock provider &amp; policy-gated execution).
          </p>
        </div>
      </div>

      {error && <div className="alert-error">{error}</div>}

      <div className="grid-two">
        <section className="card">
          <h2 style={{ marginTop: 0 }}>Submit Task Request</h2>
          <form onSubmit={handleSubmit}>
            <div className="field">
              <label htmlFor="wf-request">Task Request</label>
              <textarea
                id="wf-request"
                className="textarea"
                required
                minLength={3}
                value={requestText}
                onChange={(e) => setRequestText(e.target.value)}
                placeholder="Describe the task to research, plan, and verify..."
              />
            </div>

            <div className="field">
              <label htmlFor="wf-goal">Associated Goal (optional)</label>
              <select
                id="wf-goal"
                className="select"
                value={goalId}
                onChange={(e) => setGoalId(e.target.value)}
              >
                <option value="">None</option>
                {goals.map((g) => (
                  <option key={g.id} value={g.id}>
                    {g.title}
                  </option>
                ))}
              </select>
            </div>

            <button type="submit" className="btn btn-primary" disabled={submitting}>
              {submitting ? "Running workflow..." : "Run Workflow"}
            </button>
          </form>
        </section>

        <section className="card">
          <h2 style={{ marginTop: 0 }}>Recent Workflows</h2>
          {loading ? (
            <p className="muted">Loading workflows...</p>
          ) : workflows.length === 0 ? (
            <p className="muted">No workflows submitted yet.</p>
          ) : (
            <div className="list-stack">
              {workflows.map((wf) => (
                <div key={wf.id} className="list-row">
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 600 }}>{wf.original_request}</div>
                    <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.4rem", flexWrap: "wrap" }}>
                      <span className={stateBadgeClass(wf.state)}>{formatStateLabel(wf.state)}</span>
                      {wf.intent_classification && (
                        <span className="badge">{wf.intent_classification}</span>
                      )}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => void inspectWorkflow(wf.id)}
                  >
                    Inspect
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      {selected && (
        <section className="card" style={{ marginTop: "1.25rem" }}>
          <div className="page-header" style={{ marginBottom: "1rem" }}>
            <div>
              <h2 style={{ margin: 0 }}>Workflow Detail</h2>
              <div className="muted">{selected.id}</div>
            </div>
            <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
              <span className={stateBadgeClass(selected.state)}>
                {formatStateLabel(selected.state)}
              </span>
              {selected.state === "READY" && (
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={executing}
                  onClick={() => void handleExecute(selected.id)}
                >
                  {executing ? "Executing..." : "Execute Approved Workflow"}
                </button>
              )}
              {!TERMINAL_STATES.has(selected.state) && (
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  disabled={cancelling}
                  onClick={() => void handleCancel(selected.id)}
                >
                  {cancelling ? "Cancelling..." : "Cancel Workflow"}
                </button>
              )}
            </div>
          </div>

          <p className="muted" style={{ marginTop: 0 }}>
            Execution scope: registered mock tools only (no external side effects).
          </p>

          {selected.failure_info_json?.reason && (
            <div className="alert-error">
              <strong>{selected.failure_info_json.error_class ?? "Blocked / Failed"}:</strong>{" "}
              {selected.failure_info_json.reason}
            </div>
          )}

          {selected.summary && (
            <div className="alert-success">{selected.summary}</div>
          )}

          {selectedApprovals.length > 0 && (
            <div style={{ marginTop: "1rem" }}>
              <h3>Approval Requests</h3>
              <div className="list-stack">
                {selectedApprovals.map((app) => (
                  <div key={app.id} className="list-row">
                    <div style={{ flex: 1 }}>
                      <div style={{ display: "flex", gap: "0.4rem", alignItems: "center", flexWrap: "wrap" }}>
                        <span className={stateBadgeClass(app.status)}>
                          {formatStateLabel(app.status)}
                        </span>
                        <span className="badge">{app.risk_class}</span>
                        <span className="badge">{app.capability}</span>
                      </div>
                      <div className="muted" style={{ marginTop: "0.35rem" }}>
                        {app.reason}
                      </div>
                      <div className="muted" style={{ marginTop: "0.25rem", fontSize: "0.8rem" }}>
                        Action: <code>{JSON.stringify(app.action_payload_json)}</code>
                      </div>
                      {app.expires_at && (
                        <div className="muted" style={{ fontSize: "0.8rem" }}>
                          Expires: {new Date(app.expires_at).toLocaleString()}
                        </div>
                      )}
                    </div>
                    <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap" }}>
                      {app.status === "PENDING" && (
                        <>
                          <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            disabled={busyApprovalId === app.id}
                            onClick={() => void handleResolveApproval(selected.id, app.id, "approve")}
                          >
                            Approve
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            disabled={busyApprovalId === app.id}
                            onClick={() => void handleResolveApproval(selected.id, app.id, "reject")}
                          >
                            Reject
                          </button>
                        </>
                      )}
                      {(app.status === "PENDING" || app.status === "APPROVED") && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={busyApprovalId === app.id}
                          onClick={() => void handleRevokeApproval(selected.id, app.id)}
                        >
                          Revoke
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="grid-two" style={{ marginTop: "1rem" }}>
            <div>
              <h3>Plan &amp; Steps</h3>
              {!selectedPlan ? (
                <p className="muted">No plan generated.</p>
              ) : (
                <div>
                  <p className="muted">
                    <strong>Goal:</strong> {selectedPlan.goal} (Validation:{" "}
                    {selectedPlan.validation_status})
                  </p>
                  <div className="list-stack">
                    {selectedPlan.steps.map((step) => (
                      <div key={step.id} className="list-row">
                        <div>
                          <div style={{ fontWeight: 600 }}>
                            {step.step_order}. {step.title}
                          </div>
                          <div className="muted">{step.description}</div>
                          <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.4rem", flexWrap: "wrap" }}>
                            <span className={stateBadgeClass(step.status)}>{step.status}</span>
                            <span className="badge">{step.risk_class}</span>
                            <span className="badge">{step.required_capability}</span>
                            {step.policy_decision && (
                              <span className="badge">Policy: {step.policy_decision}</span>
                            )}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>

            <div>
              <h3>Verification Results</h3>
              {selected.verification_records.length === 0 ? (
                <p className="muted">No verification records yet.</p>
              ) : (
                <div className="list-stack">
                  {selected.verification_records.map((ver) => (
                    <div key={ver.id} className="list-row">
                      <div>
                        <div style={{ fontWeight: 600 }}>
                          Status:{" "}
                          <span className={ver.status === "passed" ? "badge badge-success" : "badge badge-danger"}>
                            {ver.status}
                          </span>
                        </div>
                        <div className="muted" style={{ marginTop: "0.25rem" }}>
                          {ver.actual_result}
                        </div>
                        {ver.failure_explanation && (
                          <div style={{ color: "var(--danger)", fontSize: "0.85rem" }}>
                            {ver.failure_explanation}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              <h3 style={{ marginTop: "1.25rem" }}>Agent Activity</h3>
              {selected.agent_runs.length === 0 ? (
                <p className="muted">No agent runs recorded.</p>
              ) : (
                <div className="list-stack">
                  {selected.agent_runs.map((run) => (
                    <div key={run.id} className="list-row">
                      <div>
                        <div style={{ fontWeight: 600 }}>{run.agent_role}</div>
                        <div className="muted">
                          {run.model_provider}/{run.model_name}
                        </div>
                      </div>
                      <span className="badge">{run.status}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <h3 style={{ marginTop: "1.25rem" }}>Workflow Events</h3>
          <div className="list-stack">
            {selectedEvents.map((ev) => (
              <div key={ev.id} className="list-row">
                <div>
                  <div style={{ fontWeight: 600 }}>
                    {ev.from_state ? `${ev.from_state} → ${ev.to_state}` : ev.to_state} (
                    {ev.event_type})
                  </div>
                  {ev.reason && <div className="muted">{ev.reason}</div>}
                </div>
                <span className="muted">{new Date(ev.created_at).toLocaleString()}</span>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
