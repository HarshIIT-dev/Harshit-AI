import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type { Goal, GoalStatus, Priority } from "../api/types";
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
  const [progress, setProgress] = useState(0);
  const [submitting, setSubmitting] = useState(false);

  const [deleteTarget, setDeleteTarget] = useState<Goal | null>(null);
  const [deleting, setDeleting] = useState(false);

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
    setProgress(0);
  }

  function startEdit(goal: Goal) {
    setEditingId(goal.id);
    setTitle(goal.title);
    setDescription(goal.description);
    setCategory(goal.category);
    setStatus(goal.status);
    setPriority(goal.priority);
    setTargetDate(goal.target_date ?? "");
    setProgress(goal.progress);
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
        progress,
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

            <div className="field">
              <label htmlFor="goal-progress">Progress ({progress}%)</label>
              <input
                id="goal-progress"
                type="range"
                min={0}
                max={100}
                value={progress}
                onChange={(e) => setProgress(Number(e.target.value))}
              />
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
                      <span className="badge badge-success">{goal.progress}%</span>
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: "0.4rem" }}>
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
    </div>
  );
}
