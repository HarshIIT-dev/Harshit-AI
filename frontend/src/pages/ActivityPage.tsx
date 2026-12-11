import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import type { AuditEvent } from "../api/types";

export function ActivityPage() {
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [total, setTotal] = useState(0);
  const [entityFilter, setEntityFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const limit = 25;

  const loadActivity = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.listActivity({
        entity_type: entityFilter || undefined,
        limit,
        offset,
      });
      setEvents(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load activity history.");
    } finally {
      setLoading(false);
    }
  }, [entityFilter, offset]);

  useEffect(() => {
    void loadActivity();
  }, [loadActivity]);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Activity History</h1>
          <p className="muted" style={{ margin: "0.25rem 0 0" }}>
            {total} recorded audit event{total === 1 ? "" : "s"}
          </p>
        </div>
        <select
          aria-label="Filter activity by entity type"
          className="select"
          style={{ width: "auto" }}
          value={entityFilter}
          onChange={(e) => {
            setOffset(0);
            setEntityFilter(e.target.value);
          }}
        >
          <option value="">All entities</option>
          <option value="user">User</option>
          <option value="user_session">Session</option>
          <option value="goal">Goal</option>
          <option value="project">Project</option>
          <option value="task">Task</option>
        </select>
      </div>

      {error && <div className="alert-error">{error}</div>}

      <section className="card">
        {loading ? (
          <p className="muted">Loading activity...</p>
        ) : events.length === 0 ? (
          <p className="muted">No audit events found.</p>
        ) : (
          <div className="list-stack">
            {events.map((ev) => (
              <div key={ev.id} className="list-row">
                <div>
                  <div style={{ fontWeight: 600 }}>{ev.event_type}</div>
                  <div className="muted">
                    Entity: {ev.entity_type} {ev.entity_id ? `(${ev.entity_id})` : ""}
                  </div>
                  {Object.keys(ev.metadata_json).length > 0 && (
                    <div className="muted" style={{ marginTop: "0.25rem" }}>
                      {JSON.stringify(ev.metadata_json)}
                    </div>
                  )}
                </div>
                <span className="muted">{new Date(ev.created_at).toLocaleString()}</span>
              </div>
            ))}
          </div>
        )}

        {total > limit && (
          <div style={{ display: "flex", justifyContent: "space-between", marginTop: "1rem" }}>
            <button
              type="button"
              className="btn btn-sm"
              disabled={offset === 0}
              onClick={() => setOffset((prev) => Math.max(0, prev - limit))}
            >
              Previous
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={offset + limit >= total}
              onClick={() => setOffset((prev) => prev + limit)}
            >
              Next
            </button>
          </div>
        )}
      </section>
    </div>
  );
}
