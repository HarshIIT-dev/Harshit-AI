import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import type {
  Goal,
  IdentityProfileOverview,
  MemoryCategory,
  MemoryConfirmationStatus,
  MemoryDetail,
  MemoryItem,
  MemoryProvenanceType,
  MemoryStatus,
  MemorySummaryCounts,
  Project,
} from "../api/types";
import { ConfirmDialog } from "../components/ConfirmDialog";

const CATEGORIES: Array<{ id: "all" | MemoryCategory; label: string }> = [
  { id: "all", label: "All" },
  { id: "semantic", label: "Semantic" },
  { id: "episodic", label: "Episodic" },
  { id: "procedural", label: "Procedural" },
  { id: "project", label: "Project" },
  { id: "goal", label: "Goal" },
  { id: "working", label: "Working" },
];

const PROVENANCE_LABELS: Record<MemoryProvenanceType, string> = {
  user_stated: "User Stated",
  user_confirmed: "User Confirmed",
  document_derived: "Document Derived",
  workflow_derived: "Workflow Derived",
  external_import: "External Import",
  ai_inferred: "AI Inferred (Not User-Stated)",
};

const CATEGORY_LABELS: Record<MemoryCategory, string> = {
  semantic: "Semantic",
  episodic: "Episodic",
  procedural: "Procedural",
  project: "Project",
  goal: "Goal",
  working: "Working",
};

const PAGE_SIZE = 10;

export function MemoryPage() {
  const [summary, setSummary] = useState<MemorySummaryCounts | null>(null);
  const [identity, setIdentity] = useState<IdentityProfileOverview | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [pendingItems, setPendingItems] = useState<MemoryItem[]>([]);

  const [items, setItems] = useState<MemoryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [searchExplanations, setSearchExplanations] = useState<Record<string, string>>({});

  const [categoryFilter, setCategoryFilter] = useState<"all" | MemoryCategory>("all");
  const [statusFilter, setStatusFilter] = useState<"all" | MemoryStatus>("active");
  const [confirmFilter, setConfirmFilter] = useState<"all" | MemoryConfirmationStatus>("all");
  const [provFilter, setProvFilter] = useState<"all" | MemoryProvenanceType>("all");
  const [projectFilter, setProjectFilter] = useState<string>("");
  const [goalFilter, setGoalFilter] = useState<string>("");
  const [includeExpired, setIncludeExpired] = useState(false);

  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");

  const [selectedDetail, setSelectedDetail] = useState<MemoryDetail | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editContent, setEditContent] = useState("");

  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [busyAction, setBusyAction] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [feedbackMsg, setFeedbackMsg] = useState<string | null>(null);

  const [confirmDialog, setConfirmDialog] = useState<{
    kind: "archive" | "restore" | "delete";
    memory: MemoryItem;
  } | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
      setOffset(0);
    }, 250);
    return () => clearTimeout(timer);
  }, [searchInput]);

  const loadHeaderAndPending = useCallback(async () => {
    try {
      const [sumRes, idRes, pendRes, projRes, goalRes] = await Promise.all([
        api.getMemorySummary(),
        api.getIdentityOverview(),
        api.listMemories({ status: "pending", limit: 10, offset: 0 }),
        api.listProjects({ limit: 50 }),
        api.listGoals({ limit: 50 }),
      ]);
      setSummary(sumRes);
      setIdentity(idRes);
      setPendingItems(pendRes.items);
      setProjects(projRes.items);
      setGoals(goalRes.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load memory overview.");
    }
  }, []);

  const loadMemoriesList = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (debouncedQuery) {
        const res = await api.searchMemories({
          q: debouncedQuery,
          category: categoryFilter === "all" ? undefined : categoryFilter,
          project_id: projectFilter || undefined,
          goal_id: goalFilter || undefined,
          limit: 25,
        });
        const explanations: Record<string, string> = {};
        const hitItems = res.hits.map((h) => {
          explanations[h.item.id] = h.retrieval_explanation;
          return h.item;
        });
        setSearchExplanations(explanations);
        setItems(hitItems);
        setTotal(hitItems.length);
      } else {
        setSearchExplanations({});
        const res = await api.listMemories({
          category: categoryFilter === "all" ? undefined : categoryFilter,
          status: statusFilter === "all" ? undefined : statusFilter,
          confirmation_status: confirmFilter === "all" ? undefined : confirmFilter,
          provenance_type: provFilter === "all" ? undefined : provFilter,
          project_id: projectFilter || undefined,
          goal_id: goalFilter || undefined,
          include_expired: includeExpired,
          limit: PAGE_SIZE,
          offset,
        });
        setItems(res.items);
        setTotal(res.total);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load memories.");
    } finally {
      setLoading(false);
    }
  }, [
    debouncedQuery,
    categoryFilter,
    statusFilter,
    confirmFilter,
    provFilter,
    projectFilter,
    goalFilter,
    includeExpired,
    offset,
  ]);

  useEffect(() => {
    void loadHeaderAndPending();
  }, [loadHeaderAndPending]);

  useEffect(() => {
    void loadMemoriesList();
  }, [loadMemoriesList]);

  async function inspectMemory(id: string) {
    setDetailLoading(true);
    setError(null);
    try {
      const detail = await api.getMemoryDetail(id);
      setSelectedDetail(detail);
      setEditTitle(detail.title);
      setEditContent(detail.content);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load memory details.");
    } finally {
      setDetailLoading(false);
    }
  }

  async function refreshAll(keepSelectedId?: string) {
    await Promise.all([loadHeaderAndPending(), loadMemoriesList()]);
    if (keepSelectedId) {
      await inspectMemory(keepSelectedId);
    }
  }

  async function handleSaveEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedDetail) return;
    setBusyAction(true);
    setError(null);
    setFeedbackMsg(null);
    try {
      await api.updateMemory(selectedDetail.id, {
        expected_revision: selectedDetail.revision_number,
        title: editTitle,
        content: editContent,
      });
      setFeedbackMsg("Memory updated and new revision recorded.");
      await refreshAll(selectedDetail.id);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Failed to update memory. It may have been modified elsewhere.",
      );
    } finally {
      setBusyAction(false);
    }
  }

  async function handleConfirmDecision(memoryId: string, confirm: boolean) {
    setBusyAction(true);
    setError(null);
    setFeedbackMsg(null);
    try {
      await api.confirmMemory(memoryId, confirm);
      setFeedbackMsg(confirm ? "Memory confirmed." : "Memory candidate rejected.");
      await refreshAll(selectedDetail?.id === memoryId ? memoryId : undefined);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Confirmation action failed.");
    } finally {
      setBusyAction(false);
    }
  }

  async function handleConfirmDialogAction() {
    if (!confirmDialog) return;
    const { kind, memory } = confirmDialog;
    setConfirmDialog(null);
    setBusyAction(true);
    setError(null);
    setFeedbackMsg(null);
    try {
      if (kind === "archive") {
        await api.archiveMemory(memory.id);
        setFeedbackMsg("Memory archived (excluded from retrieval, revisions preserved).");
        await refreshAll(selectedDetail?.id === memory.id ? memory.id : undefined);
      } else if (kind === "restore") {
        await api.restoreMemory(memory.id);
        setFeedbackMsg("Memory restored.");
        await refreshAll(selectedDetail?.id === memory.id ? memory.id : undefined);
      } else {
        await api.deleteMemoryPermanently(memory.id);
        setFeedbackMsg("Memory permanently deleted.");
        if (selectedDetail?.id === memory.id) {
          setSelectedDetail(null);
        }
        await refreshAll();
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Operation failed.");
    } finally {
      setBusyAction(false);
    }
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 style={{ margin: 0 }}>Memory & Identity</h1>
          <p className="muted" style={{ margin: "4px 0 0" }}>
            Inspect, confirm, correct, archive, or permanently delete PAIOS memories.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-secondary"
          onClick={() => void refreshAll(selectedDetail?.id)}
        >
          Refresh
        </button>
      </div>

      {error && (
        <div className="alert-error" style={{ marginBottom: 16 }}>
          {error}
          <button
            type="button"
            className="btn btn-secondary"
            style={{ marginLeft: 12 }}
            onClick={() => void refreshAll(selectedDetail?.id)}
          >
            Retry
          </button>
        </div>
      )}

      {feedbackMsg && (
        <div className="card" style={{ marginBottom: 16, borderColor: "var(--accent)" }}>
          {feedbackMsg}
        </div>
      )}

      {/* Overview Stats */}
      <div className="grid grid-4" style={{ marginBottom: 20 }}>
        <div className="card">
          <div className="muted">Total Memories</div>
          <div style={{ fontSize: 24, fontWeight: 700 }}>{summary?.total_count ?? "—"}</div>
        </div>
        <div className="card">
          <div className="muted">Active (Eligible)</div>
          <div style={{ fontSize: 24, fontWeight: 700 }}>{summary?.active_count ?? "—"}</div>
        </div>
        <div className="card">
          <div className="muted">Pending Confirmation</div>
          <div style={{ fontSize: 24, fontWeight: 700 }}>{summary?.pending_count ?? "—"}</div>
        </div>
        <div className="card">
          <div className="muted">Archived / Conflicting</div>
          <div style={{ fontSize: 24, fontWeight: 700 }}>
            {summary ? `${summary.archived_count} / ${summary.conflicting_count}` : "—"}
          </div>
        </div>
      </div>

      {/* Read-only Identity Profile Overview */}
      {identity && (
        <div className="card" style={{ marginBottom: 20 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <h2 style={{ margin: 0, fontSize: 16 }}>
              Active Identity Profile (Read-Only)
              {identity.version !== null ? ` · v${identity.version}` : ""}
            </h2>
            <span className="badge">
              {identity.configured ? "Versioned Profile" : "Account Defaults"}
            </span>
          </div>
          {identity.background_summary && (
            <p style={{ margin: "8px 0" }}>{identity.background_summary}</p>
          )}
          <div className="grid grid-2" style={{ gap: 12, marginTop: 8 }}>
            <div>
              <strong style={{ fontSize: 13 }}>Principles:</strong>{" "}
              <span className="muted">
                {identity.principles.length ? identity.principles.join(" · ") : "None set"}
              </span>
            </div>
            <div>
              <strong style={{ fontSize: 13 }}>Skills:</strong>{" "}
              <span className="muted">
                {identity.skills.length ? identity.skills.join(", ") : "None set"}
              </span>
            </div>
            <div>
              <strong style={{ fontSize: 13 }}>Reserved Decisions:</strong>{" "}
              <span className="muted">
                {identity.reserved_decisions.length
                  ? identity.reserved_decisions.join(", ")
                  : "None set"}
              </span>
            </div>
            <div>
              <strong style={{ fontSize: 13 }}>Preferences & Constraints:</strong>{" "}
              <span className="muted">
                {Object.keys(identity.preferences).length} prefs ·{" "}
                {Object.keys(identity.constraints).length} constraints
              </span>
            </div>
          </div>
        </div>
      )}

      {/* Pending Confirmation Queue */}
      {pendingItems.length > 0 && (
        <div className="card" style={{ marginBottom: 20 }}>
          <h2 style={{ marginTop: 0, fontSize: 16 }}>Pending Confirmations ({pendingItems.length})</h2>
          <div style={{ display: "grid", gap: 10 }}>
            {pendingItems.map((cand) => (
              <div
                key={cand.id}
                style={{
                  padding: 12,
                  border: "1px solid var(--border)",
                  borderRadius: 8,
                  display: "flex",
                  justifyContent: "space-between",
                  gap: 12,
                  alignItems: "center",
                }}
              >
                <div>
                  <div style={{ fontWeight: 600 }}>
                    {cand.title || "Untitled Candidate"}{" "}
                    <span className="badge">{CATEGORY_LABELS[cand.category]}</span>{" "}
                    <span className="badge">{PROVENANCE_LABELS[cand.provenance_type]}</span>
                    {cand.has_conflict && <span className="badge">Conflict Detected</span>}
                  </div>
                  <div className="muted" style={{ fontSize: 13, marginTop: 4 }}>
                    {cand.content.slice(0, 140)}
                    {cand.content.length > 140 ? "…" : ""}
                  </div>
                  <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                    Confidence estimate: {Math.round(cand.confidence * 100)}%
                    {cand.source_ref ? ` · Source: ${cand.source_ref}` : ""}
                  </div>
                </div>
                <div style={{ display: "flex", gap: 8, flexShrink: 0 }}>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={busyAction}
                    onClick={() => void handleConfirmDecision(cand.id, true)}
                  >
                    Confirm
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    disabled={busyAction}
                    onClick={() => void handleConfirmDecision(cand.id, false)}
                  >
                    Reject
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    onClick={() => void inspectMemory(cand.id)}
                  >
                    Inspect
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Category Tabs & Search/Filter Controls */}
      <div className="card" style={{ marginBottom: 20 }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
          {CATEGORIES.map((cat) => (
            <button
              key={cat.id}
              type="button"
              className={`btn ${categoryFilter === cat.id ? "btn-primary" : "btn-secondary"}`}
              onClick={() => {
                setCategoryFilter(cat.id);
                setOffset(0);
              }}
            >
              {cat.label}
            </button>
          ))}
        </div>

        <div className="grid grid-3" style={{ gap: 10 }}>
          <input
            aria-label="Search memories"
            type="search"
            placeholder="Search memories (PostgreSQL full-text)..."
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
          />
          <select
            aria-label="Filter by status"
            value={statusFilter}
            disabled={Boolean(debouncedQuery)}
            onChange={(e) => {
              setStatusFilter(e.target.value as "all" | MemoryStatus);
              setOffset(0);
            }}
          >
            <option value="all">All Statuses</option>
            <option value="active">Active</option>
            <option value="pending">Pending</option>
            <option value="archived">Archived</option>
            <option value="superseded">Superseded</option>
          </select>
          <select
            aria-label="Filter by provenance"
            value={provFilter}
            disabled={Boolean(debouncedQuery)}
            onChange={(e) => {
              setProvFilter(e.target.value as "all" | MemoryProvenanceType);
              setOffset(0);
            }}
          >
            <option value="all">All Provenances</option>
            {Object.entries(PROVENANCE_LABELS).map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </select>
          <select
            aria-label="Filter by confirmation"
            value={confirmFilter}
            disabled={Boolean(debouncedQuery)}
            onChange={(e) => {
              setConfirmFilter(e.target.value as "all" | MemoryConfirmationStatus);
              setOffset(0);
            }}
          >
            <option value="all">All Confirmation States</option>
            <option value="confirmed">Confirmed</option>
            <option value="unconfirmed">Unconfirmed</option>
            <option value="rejected">Rejected</option>
          </select>
          <select
            aria-label="Filter by project"
            value={projectFilter}
            onChange={(e) => {
              setProjectFilter(e.target.value);
              setOffset(0);
            }}
          >
            <option value="">All Projects</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          <select
            aria-label="Filter by goal"
            value={goalFilter}
            onChange={(e) => {
              setGoalFilter(e.target.value);
              setOffset(0);
            }}
          >
            <option value="">All Goals</option>
            {goals.map((g) => (
              <option key={g.id} value={g.id}>
                {g.title}
              </option>
            ))}
          </select>
        </div>

        <label style={{ display: "inline-flex", alignItems: "center", gap: 6, marginTop: 10 }}>
          <input
            type="checkbox"
            checked={includeExpired}
            disabled={Boolean(debouncedQuery)}
            onChange={(e) => {
              setIncludeExpired(e.target.checked);
              setOffset(0);
            }}
          />
          <span className="muted" style={{ fontSize: 13 }}>
            Include expired memories
          </span>
        </label>
      </div>

      {/* Main Split: List + Detail */}
      <div className="grid grid-2" style={{ alignItems: "start", gap: 20 }}>
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>
            {debouncedQuery ? `Search Results (${total})` : `Memories (${total})`}
          </h2>
          {loading ? (
            <p className="muted">Loading memories...</p>
          ) : items.length === 0 ? (
            <p className="muted">No memories match the current category and filters.</p>
          ) : (
            <div style={{ display: "grid", gap: 10 }}>
              {items.map((m) => (
                <div
                  key={m.id}
                  style={{
                    padding: 12,
                    border: "1px solid var(--border)",
                    borderRadius: 8,
                    background:
                      selectedDetail?.id === m.id ? "rgba(99, 102, 241, 0.08)" : undefined,
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <strong>{m.title || "Untitled Memory"}</strong>
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => void inspectMemory(m.id)}
                    >
                      Inspect
                    </button>
                  </div>
                  <p className="muted" style={{ margin: "6px 0", fontSize: 13 }}>
                    {m.content.slice(0, 120)}
                    {m.content.length > 120 ? "…" : ""}
                  </p>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6, fontSize: 12 }}>
                    <span className="badge">{CATEGORY_LABELS[m.category]}</span>
                    <span className="badge">{PROVENANCE_LABELS[m.provenance_type]}</span>
                    <span className="badge">
                      {m.confirmation_status === "confirmed" ? "Confirmed" : "Unconfirmed"}
                    </span>
                    {m.has_conflict && <span className="badge">Conflict</span>}
                    {m.status === "archived" && <span className="badge">Archived</span>}
                    {m.is_expired && <span className="badge">Expired</span>}
                  </div>
                  {searchExplanations[m.id] && (
                    <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
                      {searchExplanations[m.id]}
                    </div>
                  )}
                  <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>
                    Updated: {new Date(m.updated_at).toLocaleString()}
                  </div>
                </div>
              ))}
            </div>
          )}

          {!debouncedQuery && total > PAGE_SIZE && (
            <div style={{ display: "flex", justifyContent: "space-between", marginTop: 12 }}>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              >
                Previous
              </button>
              <span className="muted" style={{ fontSize: 13 }}>
                Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
              </span>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={offset + PAGE_SIZE >= total}
                onClick={() => setOffset(offset + PAGE_SIZE)}
              >
                Next
              </button>
            </div>
          )}
        </div>

        {/* Memory Detail Panel */}
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>Memory Detail</h2>
          {detailLoading ? (
            <p className="muted">Loading detail...</p>
          ) : !selectedDetail ? (
            <p className="muted">Select a memory to inspect provenance, revisions, and controls.</p>
          ) : (
            <div style={{ display: "grid", gap: 12 }}>
              <div>
                <h3 style={{ margin: "0 0 4px" }}>{selectedDetail.title || "Untitled Memory"}</h3>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, fontSize: 12 }}>
                  <span className="badge">{CATEGORY_LABELS[selectedDetail.category]}</span>
                  <span className="badge">
                    {PROVENANCE_LABELS[selectedDetail.provenance_type]}
                  </span>
                  <span className="badge">Status: {selectedDetail.status}</span>
                  <span className="badge">
                    Confidence: {Math.round(selectedDetail.confidence * 100)}%
                  </span>
                </div>
              </div>

              <div style={{ padding: 10, border: "1px solid var(--border)", borderRadius: 8 }}>
                <strong>Retrieval Eligibility:</strong>{" "}
                {selectedDetail.retrieval_eligible ? (
                  <span>Eligible for workflow retrieval (when relevant to request)</span>
                ) : (
                  <span>
                    Excluded ({selectedDetail.exclusion_reasons.join(", ") || "Not eligible"})
                  </span>
                )}
              </div>

              <div className="muted" style={{ fontSize: 12 }}>
                Created: {new Date(selectedDetail.created_at).toLocaleString()} · Updated:{" "}
                {new Date(selectedDetail.updated_at).toLocaleString()}
                {selectedDetail.expires_at
                  ? ` · Expires: ${new Date(selectedDetail.expires_at).toLocaleString()}`
                  : ""}
                {selectedDetail.source_ref ? ` · Source: ${selectedDetail.source_ref}` : ""}
              </div>

              {selectedDetail.has_conflict && (
                <div className="alert-error">
                  Contradictory memory detected (IDs:{" "}
                  {selectedDetail.conflicting_memory_ids.join(", ")}). Both records are preserved
                  until resolved.
                </div>
              )}

              {/* Edit / Correction Form */}
              <form onSubmit={(e) => void handleSaveEdit(e)} style={{ display: "grid", gap: 8 }}>
                <label>
                  <span style={{ fontSize: 13, fontWeight: 600 }}>Title</span>
                  <input
                    type="text"
                    value={editTitle}
                    onChange={(e) => setEditTitle(e.target.value)}
                  />
                </label>
                <label>
                  <span style={{ fontSize: 13, fontWeight: 600 }}>Content</span>
                  <textarea
                    rows={4}
                    value={editContent}
                    onChange={(e) => setEditContent(e.target.value)}
                  />
                </label>
                <p className="muted" style={{ margin: 0, fontSize: 12 }}>
                  Saving edits creates immutable revision #{selectedDetail.revision_number + 1}{" "}
                  without changing provenance or confirmation status.
                </p>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                  <button type="submit" className="btn btn-primary" disabled={busyAction}>
                    Save Correction
                  </button>
                  {selectedDetail.status === "archived" ? (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      disabled={busyAction}
                      onClick={() =>
                        setConfirmDialog({ kind: "restore", memory: selectedDetail })
                      }
                    >
                      Restore
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      disabled={busyAction}
                      onClick={() =>
                        setConfirmDialog({ kind: "archive", memory: selectedDetail })
                      }
                    >
                      Archive
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busyAction}
                    onClick={() => setConfirmDialog({ kind: "delete", memory: selectedDetail })}
                  >
                    Delete Permanently
                  </button>
                </div>
              </form>

              {/* Revision History */}
              <div>
                <strong style={{ fontSize: 13 }}>
                  Revision History ({selectedDetail.revisions.length})
                </strong>
                <div style={{ display: "grid", gap: 6, marginTop: 6 }}>
                  {selectedDetail.revisions.map((rev) => (
                    <div
                      key={rev.id}
                      style={{ fontSize: 12, padding: 8, border: "1px solid var(--border)" }}
                    >
                      <strong>v{rev.revision_number}</strong> · {rev.change_source} ({rev.actor_type}
                      ) · {new Date(rev.created_at).toLocaleString()}
                      <div className="muted" style={{ marginTop: 2 }}>
                        {rev.updated_content}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </div>
      </div>

      {confirmDialog && (
        <ConfirmDialog
          open={true}
          title={
            confirmDialog.kind === "delete"
              ? "Permanently Delete Memory?"
              : confirmDialog.kind === "archive"
                ? "Archive Memory?"
                : "Restore Memory?"
          }
          message={
            confirmDialog.kind === "delete"
              ? "This action is irreversible. The memory, its revision history, relationships, feedback, and access logs will be permanently removed."
              : confirmDialog.kind === "archive"
                ? "Archiving preserves this memory and its revision history, while excluding it from normal workflow retrieval."
                : "Restoring makes this archived memory eligible again according to its confirmation and expiration state."
          }
          confirmLabel={
            confirmDialog.kind === "delete"
              ? "Delete Permanently"
              : confirmDialog.kind === "archive"
                ? "Archive Memory"
                : "Restore Memory"
          }
          busy={busyAction}
          onConfirm={() => void handleConfirmDialogAction()}
          onCancel={() => setConfirmDialog(null)}
        />
      )}
    </div>
  );
}
