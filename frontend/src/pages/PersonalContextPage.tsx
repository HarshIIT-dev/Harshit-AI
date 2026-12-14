import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api/client";
import type { ContextScope, PersonalContextSnapshot } from "../api/types";

const SCOPES: Array<{ id: ContextScope; label: string }> = [
  { id: "unified", label: "Unified" },
  { id: "career", label: "Career" },
  { id: "learning", label: "Learning" },
  { id: "projects", label: "Projects" },
  { id: "personal", label: "Personal" },
  { id: "unclassified", label: "Unclassified" },
];

export function PersonalContextPage() {
  const [scope, setScope] = useState<ContextScope>("unified");
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [snapshot, setSnapshot] = useState<PersonalContextSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const requestSeqRef = useRef(0);
  const activeAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(query);
    }, 250);
    return () => clearTimeout(timer);
  }, [query]);

  const loadSnapshot = useCallback(async (selectedScope: ContextScope, searchQuery: string) => {
    activeAbortRef.current?.abort();
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    activeAbortRef.current = controller;
    const reqId = ++requestSeqRef.current;

    setLoading(true);
    setError(null);
    setSnapshot(null);
    try {
      const data = await api.getPersonalContext(
        {
          scope: selectedScope,
          q: searchQuery.trim() || undefined,
        },
        controller?.signal,
      );
      if (reqId !== requestSeqRef.current) {
        return;
      }
      setSnapshot(data);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      if (reqId !== requestSeqRef.current) {
        return;
      }
      setSnapshot(null);
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to load assembled personal context snapshot.",
      );
    } finally {
      if (reqId === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadSnapshot(scope, debouncedQuery);
    return () => {
      activeAbortRef.current?.abort();
    };
  }, [loadSnapshot, scope, debouncedQuery]);

  const omittedTotal = snapshot
    ? Object.values(snapshot.limits.omitted_counts).reduce((sum, n) => sum + n, 0)
    : 0;

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1 style={{ margin: 0 }}>Personal Context</h1>
          <p className="muted" style={{ margin: "4px 0 0" }}>
            Read-only assembled context snapshot (schema v1.0). Reflects bounded stored
            records rather than a complete representation of your life.
          </p>
        </div>
        <button
          type="button"
          className="btn"
          onClick={() => void loadSnapshot(scope, query)}
          disabled={loading}
        >
          Refresh Snapshot
        </button>
      </div>

      <div className="card">
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: 8,
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }} role="tablist" aria-label="Context domain scope">
            {SCOPES.map((item) => (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={scope === item.id}
                className={`btn${scope === item.id ? " btn-primary" : ""}`}
                onClick={() => setScope(item.id)}
              >
                {item.label}
              </button>
            ))}
          </div>

          <input
            type="search"
            aria-label="Filter memories by keyword"
            placeholder="Optional memory search query..."
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            style={{ minWidth: 240 }}
          />
        </div>
      </div>

      {loading && (
        <div className="card">
          <p className="muted" style={{ margin: 0 }}>
            Assembling personal context snapshot...
          </p>
        </div>
      )}

      {!loading && error && (
        <div className="card">
          <div className="alert-error">{error}</div>
        </div>
      )}

      {!loading && !error && snapshot && (
        <>
          <div className="card">
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                gap: 12,
                justifyContent: "space-between",
                alignItems: "center",
              }}
            >
              <div>
                <strong>Scope:</strong> {snapshot.requested_scope} ·{" "}
                <strong>Domains:</strong> {snapshot.selected_domains.join(", ")}
              </div>
              <div className="muted" style={{ fontSize: "0.875rem" }}>
                Generated: {new Date(snapshot.generated_at).toLocaleString()} · Size:{" "}
                {snapshot.limits.serialized_bytes} / {snapshot.limits.max_serialized_bytes} B
              </div>
            </div>
            {(omittedTotal > 0 || snapshot.limits.truncated_for_size) && (
              <div className="alert-warning" style={{ marginTop: 12 }}>
                <strong>Context Limits Applied:</strong> {omittedTotal} item(s) omitted (
                {snapshot.limits.omission_reasons.join(", ")}).
              </div>
            )}
          </div>

          <div className="card">
            <h2 style={{ marginTop: 0 }}>Unified Identity</h2>
            <p style={{ margin: "4px 0" }}>
              <strong>Name:</strong> {snapshot.identity.preferred_name}{" "}
              <span className="muted">
                ({snapshot.identity.configured ? `Profile v${snapshot.identity.version}` : "Fallback user profile"})
              </span>
            </p>
            {snapshot.identity.background_summary && (
              <p className="muted">{snapshot.identity.background_summary}</p>
            )}
            {snapshot.identity.principles.length > 0 && (
              <p style={{ margin: "6px 0" }}>
                <strong>Principles:</strong> {snapshot.identity.principles.join(" · ")}
              </p>
            )}
            {snapshot.identity.skills.length > 0 && (
              <p style={{ margin: "6px 0" }}>
                <strong>Skills:</strong> {snapshot.identity.skills.join(", ")}
              </p>
            )}
          </div>

          {snapshot.unresolved_contradictions.length > 0 && (
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Unresolved Contradictions</h2>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {snapshot.unresolved_contradictions.map((c) => (
                  <li key={`${c.memory_id}-${c.conflicting_memory_id}`}>
                    <strong>{c.memory_title}</strong> contradicts{" "}
                    <strong>{c.conflicting_memory_title}</strong> ({c.resolution_status})
                  </li>
                ))}
              </ul>
            </div>
          )}

          {snapshot.missing_information.length > 0 && (
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Missing Information</h2>
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {snapshot.missing_information.map((m, idx) => (
                  <li key={`${m.area}-${idx}`}>
                    <strong>{m.area}:</strong> {m.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))",
              gap: 16,
            }}
          >
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Active Goals ({snapshot.active_goals.length})</h2>
              {snapshot.active_goals.length === 0 ? (
                <p className="muted">No active goals in this scope.</p>
              ) : (
                <ul style={{ margin: 0, paddingLeft: 18 }}>
                  {snapshot.active_goals.map((g) => (
                    <li key={g.id} style={{ marginBottom: 8 }}>
                      <strong>{g.title}</strong> ({g.domain} ·{" "}
                      {g.measurable &&
                      g.completion_percentage !== null &&
                      g.completion_percentage !== undefined
                        ? `${g.completion_percentage}%`
                        : "not yet measurable"}
                      )
                      <div className="muted" style={{ fontSize: "0.8rem" }}>
                        Provenance: {g.provenance.provenance_type} / {g.provenance.confirmation_state}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="card">
              <h2 style={{ marginTop: 0 }}>
                Associated Projects ({snapshot.associated_projects.length})
              </h2>
              {snapshot.associated_projects.length === 0 ? (
                <p className="muted">No active projects in this scope.</p>
              ) : (
                <ul style={{ margin: 0, paddingLeft: 18 }}>
                  {snapshot.associated_projects.map((p) => (
                    <li key={p.id} style={{ marginBottom: 8 }}>
                      <strong>{p.name}</strong> ({p.domain} · {p.status})
                      {p.architecture_summary && (
                        <div className="muted" style={{ fontSize: "0.85rem" }}>
                          {p.architecture_summary}
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="card">
              <h2 style={{ marginTop: 0 }}>Relevant Tasks ({snapshot.relevant_tasks.length})</h2>
              {snapshot.relevant_tasks.length === 0 ? (
                <p className="muted">No open tasks in this scope.</p>
              ) : (
                <ul style={{ margin: 0, paddingLeft: 18 }}>
                  {snapshot.relevant_tasks.map((t) => (
                    <li key={t.id} style={{ marginBottom: 8 }}>
                      <strong>{t.title}</strong> ({t.status} · {t.priority})
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <div className="card">
            <h2 style={{ marginTop: 0 }}>
              Eligible Memories ({snapshot.relevant_memories.length})
            </h2>
            <p className="muted" style={{ fontSize: "0.85rem" }}>
              {snapshot.untrusted_memory_notice}
            </p>
            {snapshot.relevant_memories.length === 0 ? (
              <p className="muted">No eligible confirmed memories in this scope.</p>
            ) : (
              <div className="stack">
                {snapshot.relevant_memories.map((mem) => (
                  <div
                    key={mem.id}
                    style={{
                      padding: 12,
                      border: "1px solid var(--border)",
                      borderRadius: 8,
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        gap: 8,
                        flexWrap: "wrap",
                      }}
                    >
                      <strong>{mem.title || "(Untitled memory)"}</strong>
                      <span className="muted" style={{ fontSize: "0.8rem" }}>
                        {mem.domain} · {mem.category} · {mem.provenance.provenance_type} (
                        {mem.provenance.confirmation_state}
                        {mem.provenance.confidence !== null
                          ? `, conf=${mem.provenance.confidence}`
                          : ""}
                        )
                      </span>
                    </div>
                    <p style={{ margin: "6px 0 0" }}>{mem.content}</p>
                    {mem.has_conflict && (
                      <p className="alert-warning" style={{ margin: "6px 0 0", padding: "4px 8px" }}>
                        Contradiction flagged against {mem.conflicting_memory_ids.length} memory item(s).
                      </p>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
