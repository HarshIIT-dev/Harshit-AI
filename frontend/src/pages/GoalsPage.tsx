import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type {
  Goal,
  GoalHealth,
  GoalProgress,
  GoalProposal,
  GoalStatus,
  MilestoneDependencyGraph,
  MilestoneStatus,
  Priority,
} from "../api/types";
import { ConfirmDialog } from "../components/ConfirmDialog";

export function GoalsPage() {
  const [goals, setGoals] = useState<Goal[]>([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState<GoalStatus | "">("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [category, setCategory] = useState("personal");
  const [status, setStatus] = useState<GoalStatus>("active");
  const [priority, setPriority] = useState<Priority>("medium");
  const [targetDate, setTargetDate] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [deleteTarget, setDeleteTarget] = useState<Goal | null>(null);
  const [deleting, setDeleting] = useState(false);

  // Phase 6B Goal Intelligence state
  const [selectedGoal, setSelectedGoal] = useState<Goal | null>(null);
  const [intelLoading, setIntelLoading] = useState(false);
  const [intelError, setIntelError] = useState<string | null>(null);
  const [goalProgress, setGoalProgress] = useState<GoalProgress | null>(null);
  const [goalHealth, setGoalHealth] = useState<GoalHealth | null>(null);
  const [depGraph, setDepGraph] = useState<MilestoneDependencyGraph | null>(null);
  const [proposals, setProposals] = useState<GoalProposal[]>([]);
  const [generatingProposal, setGeneratingProposal] = useState(false);
  const [actingProposalId, setActingProposalId] = useState<string | null>(null);
  const [evidenceSummary, setEvidenceSummary] = useState<Record<string, string>>({});

  const loadIntelligence = useCallback(async (goal: Goal) => {
    setSelectedGoal(goal);
    setIntelLoading(true);
    setIntelError(null);
    try {
      const [prog, hlth, graph, props] = await Promise.all([
        api.getGoalProgress(goal.id),
        api.getGoalHealth(goal.id),
        api.getMilestoneDependencies(goal.id),
        api.listGoalProposals(goal.id),
      ]);
      setGoalProgress(prog);
      setGoalHealth(hlth);
      setDepGraph(graph);
      setProposals(props);
    } catch (err) {
      setIntelError(err instanceof ApiError ? err.message : "Failed to load goal intelligence.");
    } finally {
      setIntelLoading(false);
    }
  }, []);

  async function handleGenerateProposal() {
    if (!selectedGoal) return;
    setGeneratingProposal(true);
    setIntelError(null);
    try {
      await api.generateGoalProposal(selectedGoal.id);
      await loadIntelligence(selectedGoal);
    } catch (err) {
      setIntelError(
        err instanceof ApiError ? err.message : "Failed to generate decomposition proposal.",
      );
    } finally {
      setGeneratingProposal(false);
    }
  }

  async function handleApproveProposal(prop: GoalProposal) {
    if (!selectedGoal) return;
    setActingProposalId(prop.id);
    setIntelError(null);
    try {
      await api.approveGoalProposal(selectedGoal.id, prop.id, prop.proposal_version);
      const refreshed = await api.getGoal(selectedGoal.id).catch(() => selectedGoal);
      await loadGoals();
      await loadIntelligence(refreshed);
    } catch (err) {
      setIntelError(err instanceof ApiError ? err.message : "Failed to approve proposal.");
    } finally {
      setActingProposalId(null);
    }
  }

  async function handleRejectProposal(prop: GoalProposal) {
    if (!selectedGoal) return;
    setActingProposalId(prop.id);
    setIntelError(null);
    try {
      await api.rejectGoalProposal(selectedGoal.id, prop.id, prop.proposal_version);
      await loadIntelligence(selectedGoal);
    } catch (err) {
      setIntelError(err instanceof ApiError ? err.message : "Failed to reject proposal.");
    } finally {
      setActingProposalId(null);
    }
  }

  async function handleSubmitEvidence(milestoneId: string) {
    if (!selectedGoal) return;
    const text = (evidenceSummary[milestoneId] ?? "").trim();
    if (!text) return;
    setIntelError(null);
    try {
      await api.submitMilestoneEvidence(selectedGoal.id, milestoneId, {
        summary: text,
        mark_ready_for_review: true,
      });
      setEvidenceSummary((prev) => ({ ...prev, [milestoneId]: "" }));
      const refreshed = await api.getGoal(selectedGoal.id).catch(() => selectedGoal);
      await loadIntelligence(refreshed);
    } catch (err) {
      setIntelError(err instanceof ApiError ? err.message : "Failed to submit evidence.");
    }
  }

  async function handleMilestoneStatus(milestoneId: string, nextStatus: MilestoneStatus) {
    if (!selectedGoal) return;
    setIntelError(null);
    try {
      await api.updateMilestoneStatus(
        selectedGoal.id,
        milestoneId,
        nextStatus,
        selectedGoal.version ?? 1,
      );
      const refreshed = await api.getGoal(selectedGoal.id).catch(() => selectedGoal);
      await loadGoals();
      await loadIntelligence(refreshed);
    } catch (err) {
      setIntelError(err instanceof ApiError ? err.message : "Failed to update milestone status.");
    }
  }

  const loadGoals = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.listGoals({
        status: statusFilter || undefined,
        limit: 50,
      });
      setGoals(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load goals.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    void loadGoals();
  }, [loadGoals]);

  function resetForm() {
    setEditingId(null);
    setTitle("");
    setDescription("");
    setCategory("personal");
    setStatus("active");
    setPriority("medium");
    setTargetDate("");
  }

  function startEdit(goal: Goal) {
    setEditingId(goal.id);
    setTitle(goal.title);
    setDescription(goal.description);
    setCategory(goal.category);
    setStatus(goal.status);
    setPriority(goal.priority);
    setTargetDate(goal.target_date ?? "");
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const payload = {
        title,
        description,
        category,
        status,
        priority,
        target_date: targetDate || null,
      };
      if (editingId) {
        await api.updateGoal(editingId, payload);
      } else {
        await api.createGoal(payload);
      }
      resetForm();
      await loadGoals();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save goal.");
    } finally {
      setSubmitting(false);
    }
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await api.deleteGoal(deleteTarget.id);
      setDeleteTarget(null);
      await loadGoals();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to delete goal.");
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Goals</h1>
          <p className="muted" style={{ margin: "0.25rem 0 0" }}>
            {total} total goal{total === 1 ? "" : "s"}
          </p>
        </div>
        <select
          aria-label="Filter goals by status"
          className="select"
          style={{ width: "auto" }}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value as GoalStatus | "")}
        >
          <option value="">All statuses</option>
          <option value="active">Active</option>
          <option value="paused">Paused</option>
          <option value="completed">Completed</option>
          <option value="archived">Archived</option>
        </select>
      </div>

      {error && <div className="alert-error">{error}</div>}

      <div className="grid-two">
        <section className="card">
          <h2 style={{ marginTop: 0 }}>{editingId ? "Edit Goal" : "Create Goal"}</h2>
          <form onSubmit={handleSubmit}>
            <div className="field">
              <label htmlFor="goal-title">Title</label>
              <input
                id="goal-title"
                className="input"
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="goal-desc">Description</label>
              <textarea
                id="goal-desc"
                className="textarea"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>

            <div className="grid-two" style={{ gap: "0.75rem" }}>
              <div className="field">
                <label htmlFor="goal-category">Category</label>
                <input
                  id="goal-category"
                  className="input"
                  required
                  value={category}
                  onChange={(e) => setCategory(e.target.value)}
                />
              </div>

              <div className="field">
                <label htmlFor="goal-priority">Priority</label>
                <select
                  id="goal-priority"
                  className="select"
                  value={priority}
                  onChange={(e) => setPriority(e.target.value as Priority)}
                >
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                  <option value="critical">Critical</option>
                </select>
              </div>
            </div>

            <div className="grid-two" style={{ gap: "0.75rem" }}>
              <div className="field">
                <label htmlFor="goal-status">Status</label>
                <select
                  id="goal-status"
                  className="select"
                  value={status}
                  onChange={(e) => setStatus(e.target.value as GoalStatus)}
                >
                  <option value="active">Active</option>
                  <option value="paused">Paused</option>
                  <option value="completed">Completed</option>
                  <option value="archived">Archived</option>
                </select>
              </div>

              <div className="field">
                <label htmlFor="goal-target">Target Date</label>
                <input
                  id="goal-target"
                  className="input"
                  type="date"
                  value={targetDate}
                  onChange={(e) => setTargetDate(e.target.value)}
                />
              </div>
            </div>

            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button type="submit" className="btn btn-primary" disabled={submitting}>
                {submitting ? "Saving..." : editingId ? "Update Goal" : "Create Goal"}
              </button>
              {editingId && (
                <button type="button" className="btn" onClick={resetForm}>
                  Cancel
                </button>
              )}
            </div>
          </form>
        </section>

        <section className="card">
          <h2 style={{ marginTop: 0 }}>Your Goals</h2>
          {loading ? (
            <p className="muted">Loading goals...</p>
          ) : goals.length === 0 ? (
            <p className="muted">No goals match the current filter.</p>
          ) : (
            <div className="list-stack">
              {goals.map((goal) => (
                <div key={goal.id} className="list-row">
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 600 }}>{goal.title}</div>
                    {goal.description && (
                      <div className="muted" style={{ marginTop: "0.2rem" }}>
                        {goal.description}
                      </div>
                    )}
                    <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.5rem", flexWrap: "wrap" }}>
                      <span className="badge">{goal.category}</span>
                      <span className="badge">{goal.status}</span>
                      <span className="badge">{goal.priority}</span>
                      <span
                        className={
                          goal.measurable &&
                          goal.completion_percentage !== null &&
                          goal.completion_percentage !== undefined
                            ? "badge badge-success"
                            : "badge"
                        }
                      >
                        {goal.measurable &&
                        goal.completion_percentage !== null &&
                        goal.completion_percentage !== undefined
                          ? `${goal.completion_percentage}%`
                          : "Not yet measurable"}
                      </span>
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void loadIntelligence(goal)}
                    >
                      Intelligence
                    </button>
                    <button type="button" className="btn btn-sm" onClick={() => startEdit(goal)}>
                      Edit
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={() => setDeleteTarget(goal)}
                    >
                      Delete
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      <ConfirmDialog
        open={deleteTarget !== null}
        title="Delete Goal"
        message={`Are you sure you want to delete "${deleteTarget?.title ?? ""}"? Linked projects and tasks will remain unlinked.`}
        busy={deleting}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleteTarget(null)}
      />

      {selectedGoal && (
        <section className="card" style={{ marginTop: "1.25rem" }}>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "0.75rem",
            }}
          >
            <div>
              <h2 style={{ margin: 0 }}>Goal Intelligence: {selectedGoal.title}</h2>
              <p className="muted" style={{ margin: "0.2rem 0 0" }}>
                Deterministic progress &amp; health from persisted milestones. AI proposals remain
                unapplied until explicitly approved.
              </p>
            </div>
            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={generatingProposal || intelLoading}
                onClick={() => void handleGenerateProposal()}
              >
                {generatingProposal ? "Generating..." : "Generate Decomposition Proposal"}
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setSelectedGoal(null)}
              >
                Close
              </button>
            </div>
          </div>

          {intelLoading && <p className="muted">Loading goal intelligence...</p>}
          {intelError && <div className="alert-error" style={{ marginTop: "0.75rem" }}>{intelError}</div>}

          {!intelLoading && goalProgress && goalHealth && (
            <div className="stack" style={{ marginTop: "1rem" }}>
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
                  gap: "1rem",
                }}
              >
                <div className="card">
                  <h3 style={{ marginTop: 0 }}>Deterministic Progress</h3>
                  <p style={{ margin: "0.25rem 0" }}>
                    <strong>Status:</strong> {goalProgress.progress_state} ·{" "}
                    <strong>Completion:</strong>{" "}
                    {goalProgress.measurable && goalProgress.completion_percentage !== null
                      ? `${goalProgress.completion_percentage}%`
                      : "Not yet measurable"}
                  </p>
                  <p className="muted" style={{ fontSize: "0.85rem" }}>
                    {goalProgress.formula_note}
                  </p>
                </div>
                <div className="card">
                  <h3 style={{ marginTop: 0 }}>Goal Health: {goalHealth.health_state}</h3>
                  <p style={{ margin: "0.25rem 0" }}>{goalHealth.explanation}</p>
                  {goalHealth.underlying_facts.length > 0 && (
                    <ul style={{ margin: "0.25rem 0 0", paddingLeft: "1.1rem" }}>
                      {goalHealth.underlying_facts.map((fact, idx) => (
                        <li key={idx} className="muted" style={{ fontSize: "0.85rem" }}>
                          {fact}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>

              <div>
                <h3>Persisted Milestones ({depGraph?.milestones.length ?? 0})</h3>
                {!depGraph || depGraph.milestones.length === 0 ? (
                  <p className="muted">No persisted milestones yet.</p>
                ) : (
                  <div className="list-stack">
                    {depGraph.milestones.map((ms) => (
                      <div key={ms.id} className="list-row" style={{ flexDirection: "column", alignItems: "stretch" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", flexWrap: "wrap" }}>
                          <div>
                            <strong>{ms.title}</strong>{" "}
                            <span className="badge">{ms.status}</span>{" "}
                            <span className="badge">{ms.evidence_status}</span>{" "}
                            <span className="badge">{ms.provenance_type}</span>
                          </div>
                          <div style={{ display: "flex", gap: "0.4rem" }}>
                            {ms.status !== "completed" && (
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                onClick={() => void handleMilestoneStatus(ms.id, "completed")}
                              >
                                Complete
                              </button>
                            )}
                            {ms.status === "pending" && (
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => void handleMilestoneStatus(ms.id, "in_progress")}
                              >
                                Start
                              </button>
                            )}
                          </div>
                        </div>
                        {ms.depends_on_milestone_ids.length > 0 && (
                          <div className="muted" style={{ fontSize: "0.8rem", marginTop: "0.25rem" }}>
                            Prerequisites: {ms.depends_on_milestone_ids.length} milestone(s)
                          </div>
                        )}
                        <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.5rem" }}>
                          <input
                            type="text"
                            placeholder="Submit milestone evidence summary..."
                            value={evidenceSummary[ms.id] ?? ""}
                            onChange={(e) =>
                              setEvidenceSummary((prev) => ({ ...prev, [ms.id]: e.target.value }))
                            }
                            style={{ flex: 1 }}
                          />
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => void handleSubmitEvidence(ms.id)}
                          >
                            Submit Evidence
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div>
                <h3>AI Decomposition Proposals ({proposals.length})</h3>
                {proposals.length === 0 ? (
                  <p className="muted">No proposals generated yet.</p>
                ) : (
                  <div className="list-stack">
                    {proposals.map((prop) => (
                      <div key={prop.id} className="list-row" style={{ flexDirection: "column", alignItems: "stretch" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
                          <div>
                            <span className="badge">AI-Proposed</span>{" "}
                            <span className="badge">{prop.status}</span>{" "}
                            {prop.is_stale && <span className="badge badge-danger">Stale</span>}
                            <span className="muted" style={{ marginLeft: "0.5rem", fontSize: "0.85rem" }}>
                              {prop.model_provider}/{prop.model_name} (v{prop.proposal_version})
                            </span>
                          </div>
                          {prop.status === "READY_FOR_REVIEW" && (
                            <div style={{ display: "flex", gap: "0.4rem" }}>
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                disabled={actingProposalId === prop.id || prop.is_stale}
                                onClick={() => void handleApproveProposal(prop)}
                              >
                                Approve &amp; Apply
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm btn-danger"
                                disabled={actingProposalId === prop.id}
                                onClick={() => void handleRejectProposal(prop)}
                              >
                                Reject
                              </button>
                            </div>
                          )}
                        </div>
                        {prop.proposal_json.outcome_summary && (
                          <p style={{ margin: "0.4rem 0 0" }}>{prop.proposal_json.outcome_summary}</p>
                        )}
                        {prop.missing_information_json.length > 0 && (
                          <p className="muted" style={{ margin: "0.25rem 0 0", fontSize: "0.85rem" }}>
                            Missing info: {prop.missing_information_json.join(" · ")}
                          </p>
                        )}
                        {prop.failure_reason && (
                          <p className="alert-error" style={{ margin: "0.4rem 0 0" }}>
                            {prop.failure_reason}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
