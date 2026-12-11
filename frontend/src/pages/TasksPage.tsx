import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type { Goal, Priority, Project, Task, TaskStatus } from "../api/types";
import { ConfirmDialog } from "../components/ConfirmDialog";

export function TasksPage() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState<TaskStatus | "">("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [status, setStatus] = useState<TaskStatus>("pending");
  const [priority, setPriority] = useState<Priority>("medium");
  const [projectId, setProjectId] = useState("");
  const [goalId, setGoalId] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [deleteTarget, setDeleteTarget] = useState<Task | null>(null);
  const [deleting, setDeleting] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [taskRes, projRes, goalRes] = await Promise.all([
        api.listTasks({ status: statusFilter || undefined, limit: 50 }),
        api.listProjects({ limit: 100 }),
        api.listGoals({ limit: 100 }),
      ]);
      setTasks(taskRes.items);
      setTotal(taskRes.total);
      setProjects(projRes.items);
      setGoals(goalRes.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load tasks.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  function resetForm() {
    setEditingId(null);
    setTitle("");
    setDescription("");
    setStatus("pending");
    setPriority("medium");
    setProjectId("");
    setGoalId("");
    setDueDate("");
  }

  function startEdit(task: Task) {
    setEditingId(task.id);
    setTitle(task.title);
    setDescription(task.description);
    setStatus(task.status);
    setPriority(task.priority);
    setProjectId(task.project_id ?? "");
    setGoalId(task.goal_id ?? "");
    setDueDate(task.due_date ? task.due_date.slice(0, 16) : "");
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const payload = {
        title,
        description,
        status,
        priority,
        project_id: projectId || null,
        goal_id: goalId || null,
        due_date: dueDate ? new Date(dueDate).toISOString() : null,
      };
      if (editingId) {
        await api.updateTask(editingId, payload);
      } else {
        await api.createTask(payload);
      }
      resetForm();
      await loadData();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save task.");
    } finally {
      setSubmitting(false);
    }
  }

  async function toggleComplete(task: Task) {
    setError(null);
    try {
      const nextStatus: TaskStatus = task.status === "completed" ? "pending" : "completed";
      await api.updateTask(task.id, { status: nextStatus });
      await loadData();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to update task status.");
    }
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await api.deleteTask(deleteTarget.id);
      setDeleteTarget(null);
      await loadData();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to delete task.");
    } finally {
      setDeleting(false);
    }
  }

  const projectNameById = new Map(projects.map((p) => [p.id, p.name]));
  const goalTitleById = new Map(goals.map((g) => [g.id, g.title]));

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Tasks</h1>
          <p className="muted" style={{ margin: "0.25rem 0 0" }}>
            {total} total task{total === 1 ? "" : "s"}
          </p>
        </div>
        <select
          aria-label="Filter tasks by status"
          className="select"
          style={{ width: "auto" }}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value as TaskStatus | "")}
        >
          <option value="">All statuses</option>
          <option value="pending">Pending</option>
          <option value="in_progress">In progress</option>
          <option value="completed">Completed</option>
          <option value="cancelled">Cancelled</option>
        </select>
      </div>

      {error && <div className="alert-error">{error}</div>}

      <div className="grid-two">
        <section className="card">
          <h2 style={{ marginTop: 0 }}>{editingId ? "Edit Task" : "Create Task"}</h2>
          <form onSubmit={handleSubmit}>
            <div className="field">
              <label htmlFor="task-title">Title</label>
              <input
                id="task-title"
                className="input"
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="task-desc">Description</label>
              <textarea
                id="task-desc"
                className="textarea"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>

            <div className="grid-two" style={{ gap: "0.75rem" }}>
              <div className="field">
                <label htmlFor="task-project">Project</label>
                <select
                  id="task-project"
                  className="select"
                  value={projectId}
                  onChange={(e) => setProjectId(e.target.value)}
                >
                  <option value="">None</option>
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>

              <div className="field">
                <label htmlFor="task-goal">Goal</label>
                <select
                  id="task-goal"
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
            </div>

            <div className="grid-two" style={{ gap: "0.75rem" }}>
              <div className="field">
                <label htmlFor="task-status">Status</label>
                <select
                  id="task-status"
                  className="select"
                  value={status}
                  onChange={(e) => setStatus(e.target.value as TaskStatus)}
                >
                  <option value="pending">Pending</option>
                  <option value="in_progress">In progress</option>
                  <option value="completed">Completed</option>
                  <option value="cancelled">Cancelled</option>
                </select>
              </div>

              <div className="field">
                <label htmlFor="task-priority">Priority</label>
                <select
                  id="task-priority"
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

            <div className="field">
              <label htmlFor="task-due">Due Date &amp; Time</label>
              <input
                id="task-due"
                className="input"
                type="datetime-local"
                value={dueDate}
                onChange={(e) => setDueDate(e.target.value)}
              />
            </div>

            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button type="submit" className="btn btn-primary" disabled={submitting}>
                {submitting ? "Saving..." : editingId ? "Update Task" : "Create Task"}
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
          <h2 style={{ marginTop: 0 }}>Your Tasks</h2>
          {loading ? (
            <p className="muted">Loading tasks...</p>
          ) : tasks.length === 0 ? (
            <p className="muted">No tasks match the current filter.</p>
          ) : (
            <div className="list-stack">
              {tasks.map((task) => (
                <div key={task.id} className="list-row">
                  <div style={{ flex: 1 }}>
                    <div
                      style={{
                        fontWeight: 600,
                        textDecoration: task.status === "completed" ? "line-through" : undefined,
                      }}
                    >
                      {task.title}
                    </div>
                    {task.description && (
                      <div className="muted" style={{ marginTop: "0.2rem" }}>
                        {task.description}
                      </div>
                    )}
                    <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.5rem", flexWrap: "wrap" }}>
                      <span
                        className={`badge${task.status === "completed" ? " badge-success" : ""}`}
                      >
                        {task.status}
                      </span>
                      <span className="badge">{task.priority}</span>
                      {task.project_id && (
                        <span className="badge">
                          Project: {projectNameById.get(task.project_id) ?? "Linked"}
                        </span>
                      )}
                      {task.goal_id && (
                        <span className="badge">
                          Goal: {goalTitleById.get(task.goal_id) ?? "Linked"}
                        </span>
                      )}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      onClick={() => void toggleComplete(task)}
                    >
                      {task.status === "completed" ? "Reopen" : "Complete"}
                    </button>
                    <button type="button" className="btn btn-sm" onClick={() => startEdit(task)}>
                      Edit
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={() => setDeleteTarget(task)}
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
        title="Delete Task"
        message={`Are you sure you want to delete "${deleteTarget?.title ?? ""}"?`}
        busy={deleting}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}
