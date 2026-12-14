import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import type { DashboardSummary, Task, UserProfile } from "../api/types";
import type { NavPage } from "../components/Layout";

interface DashboardPageProps {
  user: UserProfile;
  onNavigate: (page: NavPage) => void;
}

export function DashboardPage({ user, onNavigate }: DashboardPageProps) {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyTaskId, setBusyTaskId] = useState<string | null>(null);

  const loadSummary = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getDashboardSummary();
      setSummary(data);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load dashboard summary.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSummary();
  }, [loadSummary]);

  async function handleCompleteTask(task: Task) {
    setBusyTaskId(task.id);
    try {
      await api.updateTask(task.id, { status: "completed" });
      await loadSummary();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to complete task.");
    } finally {
      setBusyTaskId(null);
    }
  }

  if (loading && !summary) {
    return <p className="muted">Loading dashboard...</p>;
  }

  if (error && !summary) {
    return (
      <div className="alert-error">
        {error}{" "}
        <button type="button" className="btn btn-sm" onClick={() => void loadSummary()}>
          Retry
        </button>
      </div>
    );
  }

  if (!summary) return null;

  const totalTasks = summary.pending_tasks_count + summary.completed_tasks_count;
  const completionPct =
    totalTasks > 0 ? Math.round((summary.completed_tasks_count / totalTasks) * 100) : 0;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Welcome back, {user.display_name}</h1>
          <p className="muted" style={{ margin: "0.25rem 0 0" }}>
            Live overview of your goals, projects, tasks, and audit trail.
          </p>
        </div>
        <button type="button" className="btn" onClick={() => void loadSummary()}>
          Refresh
        </button>
      </div>

      {error && <div className="alert-error">{error}</div>}

      <section className="grid-stats" aria-label="Summary metrics">
        <div className="card">
          <div className="muted">Active Goals</div>
          <div className="stat-value">{summary.active_goals_count}</div>
        </div>
        <div className="card">
          <div className="muted">Active Projects</div>
          <div className="stat-value">{summary.active_projects_count}</div>
        </div>
        <div className="card">
          <div className="muted">Pending Tasks</div>
          <div className="stat-value">{summary.pending_tasks_count}</div>
        </div>
        <div className="card">
          <div className="muted">Completed Tasks</div>
          <div className="stat-value" style={{ color: "var(--success)" }}>
            {summary.completed_tasks_count} ({completionPct}%)
          </div>
        </div>
        <div className="card">
          <div className="muted">Overdue Tasks</div>
          <div
            className="stat-value"
            style={{ color: summary.overdue_tasks_count > 0 ? "var(--danger)" : undefined }}
          >
            {summary.overdue_tasks_count}
          </div>
        </div>
      </section>

      <div className="grid-two">
        <section className="card">
          <div className="page-header" style={{ marginBottom: "0.75rem" }}>
            <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Today&apos;s Tasks</h2>
            <button type="button" className="btn btn-sm" onClick={() => onNavigate("tasks")}>
              Manage tasks
            </button>
          </div>
          {summary.todays_tasks.length === 0 ? (
            <p className="muted">No tasks due today.</p>
          ) : (
            <div className="list-stack">
              {summary.todays_tasks.map((task) => (
                <div key={task.id} className="list-row">
                  <div>
                    <div style={{ fontWeight: 600 }}>{task.title}</div>
                    <div className="muted">Priority: {task.priority}</div>
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    disabled={busyTaskId === task.id}
                    onClick={() => void handleCompleteTask(task)}
                  >
                    Complete
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="card">
          <div className="page-header" style={{ marginBottom: "0.75rem" }}>
            <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Overdue Tasks</h2>
          </div>
          {summary.overdue_tasks.length === 0 ? (
            <p className="muted">No overdue tasks.</p>
          ) : (
            <div className="list-stack">
              {summary.overdue_tasks.map((task) => (
                <div key={task.id} className="list-row">
                  <div>
                    <div style={{ fontWeight: 600 }}>{task.title}</div>
                    <div className="muted">
                      Due: {task.due_date ? new Date(task.due_date).toLocaleDateString() : "—"}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    disabled={busyTaskId === task.id}
                    onClick={() => void handleCompleteTask(task)}
                  >
                    Complete
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="card">
          <div className="page-header" style={{ marginBottom: "0.75rem" }}>
            <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Upcoming Deadlines (7 days)</h2>
          </div>
          {summary.upcoming_deadlines.length === 0 ? (
            <p className="muted">No upcoming deadlines in the next 7 days.</p>
          ) : (
            <div className="list-stack">
              {summary.upcoming_deadlines.map((task) => (
                <div key={task.id} className="list-row">
                  <div>
                    <div style={{ fontWeight: 600 }}>{task.title}</div>
                    <div className="muted">
                      Due: {task.due_date ? new Date(task.due_date).toLocaleDateString() : "—"}
                    </div>
                  </div>
                  <span className="badge">{task.priority}</span>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="card">
          <div className="page-header" style={{ marginBottom: "0.75rem" }}>
            <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Current Goals</h2>
            <button type="button" className="btn btn-sm" onClick={() => onNavigate("goals")}>
              View all
            </button>
          </div>
          {summary.active_goals.length === 0 ? (
            <p className="muted">No active goals yet.</p>
          ) : (
            <div className="list-stack">
              {summary.active_goals.map((goal) => (
                <div key={goal.id} className="list-row">
                  <div>
                    <div style={{ fontWeight: 600 }}>{goal.title}</div>
                    <div className="muted">{goal.category}</div>
                  </div>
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
              ))}
            </div>
          )}
        </section>

        <section className="card">
          <div className="page-header" style={{ marginBottom: "0.75rem" }}>
            <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Active Projects</h2>
            <button type="button" className="btn btn-sm" onClick={() => onNavigate("projects")}>
              View all
            </button>
          </div>
          {summary.active_projects.length === 0 ? (
            <p className="muted">No active projects yet.</p>
          ) : (
            <div className="list-stack">
              {summary.active_projects.map((project) => (
                <div key={project.id} className="list-row">
                  <div>
                    <div style={{ fontWeight: 600 }}>{project.name}</div>
                    <div className="muted">{project.description || "No description"}</div>
                  </div>
                  <span className="badge">{project.priority}</span>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="card">
          <div className="page-header" style={{ marginBottom: "0.75rem" }}>
            <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Recent Activity</h2>
            <button type="button" className="btn btn-sm" onClick={() => onNavigate("activity")}>
              Full log
            </button>
          </div>
          {summary.recent_activity.length === 0 ? (
            <p className="muted">No recorded activity yet.</p>
          ) : (
            <div className="list-stack">
              {summary.recent_activity.map((ev) => (
                <div key={ev.id} className="list-row">
                  <div>
                    <div style={{ fontWeight: 600 }}>{ev.event_type}</div>
                    <div className="muted">{ev.entity_type}</div>
                  </div>
                  <span className="muted">{new Date(ev.created_at).toLocaleString()}</span>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
