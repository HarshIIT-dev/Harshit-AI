import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type { Goal, Priority, Project, ProjectStatus } from "../api/types";
import { ConfirmDialog } from "../components/ConfirmDialog";

export function ProjectsPage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState<ProjectStatus | "">("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [goalId, setGoalId] = useState("");
  const [status, setStatus] = useState<ProjectStatus>("active");
  const [priority, setPriority] = useState<Priority>("medium");
  const [startDate, setStartDate] = useState("");
  const [targetDate, setTargetDate] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [deleteTarget, setDeleteTarget] = useState<Project | null>(null);
  const [deleting, setDeleting] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [projRes, goalRes] = await Promise.all([
        api.listProjects({ status: statusFilter || undefined, limit: 50 }),
        api.listGoals({ limit: 100 }),
      ]);
      setProjects(projRes.items);
      setTotal(projRes.total);
      setGoals(goalRes.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load projects.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  function resetForm() {
    setEditingId(null);
    setName("");
    setDescription("");
    setGoalId("");
    setStatus("active");
    setPriority("medium");
    setStartDate("");
    setTargetDate("");
  }

  function startEdit(project: Project) {
    setEditingId(project.id);
    setName(project.name);
    setDescription(project.description);
    setGoalId(project.goal_id ?? "");
    setStatus(project.status);
    setPriority(project.priority);
    setStartDate(project.start_date ?? "");
    setTargetDate(project.target_date ?? "");
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const payload = {
        name,
        description,
        goal_id: goalId || null,
        status,
        priority,
        start_date: startDate || null,
        target_date: targetDate || null,
      };
      if (editingId) {
        await api.updateProject(editingId, payload);
      } else {
        await api.createProject(payload);
      }
      resetForm();
      await loadData();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save project.");
    } finally {
      setSubmitting(false);
    }
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await api.deleteProject(deleteTarget.id);
      setDeleteTarget(null);
      await loadData();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to delete project.");
    } finally {
      setDeleting(false);
    }
  }

  const goalNameById = new Map(goals.map((g) => [g.id, g.title]));

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Projects</h1>
          <p className="muted" style={{ margin: "0.25rem 0 0" }}>
            {total} total project{total === 1 ? "" : "s"}
          </p>
        </div>
        <select
          aria-label="Filter projects by status"
          className="select"
          style={{ width: "auto" }}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value as ProjectStatus | "")}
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
          <h2 style={{ marginTop: 0 }}>{editingId ? "Edit Project" : "Create Project"}</h2>
          <form onSubmit={handleSubmit}>
            <div className="field">
              <label htmlFor="project-name">Name</label>
              <input
                id="project-name"
                className="input"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="project-desc">Description</label>
              <textarea
                id="project-desc"
                className="textarea"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="project-goal">Associated Goal</label>
              <select
                id="project-goal"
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

            <div className="grid-two" style={{ gap: "0.75rem" }}>
              <div className="field">
                <label htmlFor="project-status">Status</label>
                <select
                  id="project-status"
                  className="select"
                  value={status}
                  onChange={(e) => setStatus(e.target.value as ProjectStatus)}
                >
                  <option value="active">Active</option>
                  <option value="paused">Paused</option>
                  <option value="completed">Completed</option>
                  <option value="archived">Archived</option>
                </select>
              </div>

              <div className="field">
                <label htmlFor="project-priority">Priority</label>
                <select
                  id="project-priority"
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
                <label htmlFor="project-start">Start Date</label>
                <input
                  id="project-start"
                  className="input"
                  type="date"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                />
              </div>

              <div className="field">
                <label htmlFor="project-target">Target Date</label>
                <input
                  id="project-target"
                  className="input"
                  type="date"
                  value={targetDate}
                  onChange={(e) => setTargetDate(e.target.value)}
                />
              </div>
            </div>

            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button type="submit" className="btn btn-primary" disabled={submitting}>
                {submitting ? "Saving..." : editingId ? "Update Project" : "Create Project"}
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
          <h2 style={{ marginTop: 0 }}>Your Projects</h2>
          {loading ? (
            <p className="muted">Loading projects...</p>
          ) : projects.length === 0 ? (
            <p className="muted">No projects match the current filter.</p>
          ) : (
            <div className="list-stack">
              {projects.map((project) => (
                <div key={project.id} className="list-row">
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 600 }}>{project.name}</div>
                    {project.description && (
                      <div className="muted" style={{ marginTop: "0.2rem" }}>
                        {project.description}
                      </div>
                    )}
                    <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.5rem", flexWrap: "wrap" }}>
                      <span className="badge">{project.status}</span>
                      <span className="badge">{project.priority}</span>
                      {project.goal_id && (
                        <span className="badge badge-success">
                          Goal: {goalNameById.get(project.goal_id) ?? "Linked"}
                        </span>
                      )}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: "0.4rem" }}>
                    <button type="button" className="btn btn-sm" onClick={() => startEdit(project)}>
                      Edit
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={() => setDeleteTarget(project)}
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
        title="Delete Project"
        message={`Are you sure you want to delete "${deleteTarget?.name ?? ""}"? Linked tasks will remain unlinked.`}
        busy={deleting}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}
