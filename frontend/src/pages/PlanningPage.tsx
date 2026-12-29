import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type {
  PlanningCapacityState,
  PlanningHorizon,
  PlanningProposal,
  PrimaryDomain,
} from "../api/types";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { PlanningExecutionHistory } from "../components/PlanningExecutionHistory";
import { downloadReport } from "../utils/downloadReport";
import { ReportJobControl } from "../components/ReportJobControl";
import { ReportJobHistory } from "../components/ReportJobHistory";

const BUCKET_ORDER = ["must_do", "should_do", "optional", "deferred", "blocked"] as const;

export function PlanningPage() {
  const [capacity, setCapacity] = useState<PlanningCapacityState | null>(null);
  const [proposals, setProposals] = useState<PlanningProposal[]>([]);
  const [selected, setSelected] = useState<PlanningProposal | null>(null);
  const [horizon, setHorizon] = useState<PlanningHorizon>("daily");
  const [scopeDomain, setScopeDomain] = useState<PrimaryDomain>("career");
  const [startDate, setStartDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [weekdayHours, setWeekdayHours] = useState("6");
  const [bufferPct, setBufferPct] = useState("15");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmDecision, setConfirmDecision] = useState<"approve" | "reject" | null>(null);
  const seqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const loadData = useCallback(async (selectId?: string) => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    try {
      const [cap, listRes] = await Promise.all([
        api.getPlanningCapacity(ctrl.signal),
        api.listPlanningProposals(ctrl.signal),
      ]);
      if (seq !== seqRef.current) return;
      setCapacity(cap);
      if (cap.weekday_capacity_hours !== null) setWeekdayHours(String(cap.weekday_capacity_hours));
      setBufferPct(String(Math.round(cap.buffer_ratio * 100)));
      setProposals(listRes.items);
      if (selectId) {
        const match = listRes.items.find((p) => p.id === selectId) ?? listRes.items[0] ?? null;
        setSelected(match);
      } else if (listRes.items.length > 0) {
        setSelected(
          (prev) => listRes.items.find((p) => p.id === prev?.id) ?? listRes.items[0] ?? null,
        );
      } else {
        setSelected(null);
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      if (seq !== seqRef.current) return;
      setError(err instanceof Error ? err.message : "Failed to load planning data.");
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
    return () => abortRef.current?.abort();
  }, [loadData]);

  async function handleSaveCapacity() {
    setBusy(true);
    setError(null);
    try {
      const updated = await api.updatePlanningCapacity({
        weekday_capacity_hours: Number(weekdayHours),
        buffer_ratio: Number(bufferPct) / 100,
        expected_version: capacity?.version ?? null,
      });
      setCapacity(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update capacity.");
    } finally {
      setBusy(false);
    }
  }

  async function handleGenerate() {
    setBusy(true);
    setError(null);
    try {
      const created = await api.generatePlanningProposal({
        horizon,
        start_date: startDate,
        scope_domain: horizon === "domain" ? scopeDomain : null,
      });
      await loadData(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate proposal.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRefresh() {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await api.refreshPlanningProposal(selected.id);
      setSelected(updated);
      setProposals((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to refresh proposal.");
    } finally {
      setBusy(false);
    }
  }

  async function handleDownloadReport() {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      const report = await api.getPlanningReport(selected.id);
      downloadReport(report);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to download planning report.");
    } finally {
      setBusy(false);
    }
  }

  async function handleExclude(itemId: string) {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await api.adjustPlanningProposal(selected.id, {
        expected_version: selected.plan_version,
        item_id: itemId,
        action: "exclude",
        reason: "Excluded during owner review",
      });
      setSelected(updated);
      setProposals((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to adjust proposal.");
    } finally {
      setBusy(false);
    }
  }

  async function handleDecision() {
    if (!selected || !confirmDecision) return;
    setBusy(true);
    setError(null);
    try {
      const updated =
        confirmDecision === "approve"
          ? await api.approvePlanningProposal(selected.id, {
              expected_version: selected.plan_version,
            })
          : await api.rejectPlanningProposal(selected.id, {
              expected_version: selected.plan_version,
            });
      setSelected(updated);
      setProposals((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to resolve proposal.");
      await loadData(selected.id);
    } finally {
      setConfirmDecision(null);
      setBusy(false);
    }
  }

  const isReviewable =
    selected?.status === "READY_FOR_REVIEW" && !selected.is_stale && !selected.is_expired;

  return (
    <div className="page-stack">
      <div className="page-header">
        <div>
          <h1>Planning &amp; Prioritization</h1>
          <p className="muted">
            Deterministic planning proposals. Approval authorizes the plan snapshot only and never
            executes tasks.
          </p>
        </div>
      </div>

      {error && <div className="alert-error">{error}</div>}

      <div className="card">
        <h2>Capacity &amp; Proposal Generator</h2>
        {capacity && !capacity.capacity_configured && (
          <div className="alert-warning">
            Working capacity is not configured. PAIOS will not invent a schedule until you save
            explicit hours.
          </div>
        )}
        <div className="form-row" style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap" }}>
          <label>
            Weekday Hours
            <input
              type="number"
              min="0"
              max="16"
              step="0.5"
              value={weekdayHours}
              onChange={(e) => setWeekdayHours(e.target.value)}
            />
          </label>
          <label>
            Buffer %
            <input
              type="number"
              min="0"
              max="50"
              value={bufferPct}
              onChange={(e) => setBufferPct(e.target.value)}
            />
          </label>
          <button type="button" className="btn" disabled={busy} onClick={() => void handleSaveCapacity()}>
            Save Capacity
          </button>
        </div>

        <div
          className="form-row"
          style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", marginTop: "0.75rem" }}
        >
          <label>
            Horizon
            <select
              value={horizon}
              onChange={(e) => setHorizon(e.target.value as PlanningHorizon)}
            >
              <option value="daily">Daily</option>
              <option value="weekly">Weekly</option>
              <option value="cross_domain">Cross-Domain</option>
              <option value="domain">Domain</option>
            </select>
          </label>
          {horizon === "domain" && (
            <label>
              Domain
              <select
                value={scopeDomain}
                onChange={(e) => setScopeDomain(e.target.value as PrimaryDomain)}
              >
                <option value="career">Career</option>
                <option value="learning">Learning</option>
                <option value="projects">Projects</option>
                <option value="personal">Personal</option>
              </select>
            </label>
          )}
          <label>
            Start Date
            <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
          </label>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            onClick={() => void handleGenerate()}
          >
            Generate Proposal
          </button>
        </div>
      </div>

      {loading ? (
        <div className="card">Loading planning proposals...</div>
      ) : (
        <div style={{ display: "grid", gridTemplateColumns: "280px 1fr", gap: "1rem" }}>
          <div className="card">
            <h3>Proposals ({proposals.length})</h3>
            {proposals.length === 0 ? (
              <p className="muted">No proposals generated yet.</p>
            ) : (
              <ul className="list-plain">
                {proposals.map((p) => (
                  <li key={p.id} style={{ marginBottom: "0.5rem" }}>
                    <button
                      type="button"
                      className={`btn ${selected?.id === p.id ? "btn-primary" : ""}`}
                      style={{ width: "100%", textAlign: "left" }}
                      onClick={() => setSelected(p)}
                    >
                      <div>
                        <strong>{p.horizon}</strong> ({p.start_date})
                      </div>
                      <small>
                        {p.status} · v{p.plan_version}
                        {p.is_stale ? " · STALE" : ""}
                      </small>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="card">
            {!selected ? (
              <p className="muted">Select a proposal to review.</p>
            ) : (
              <div>
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: "0.5rem",
                    flexWrap: "wrap",
                  }}
                >
                  <div>
                    <h2 style={{ margin: 0 }}>
                      {selected.horizon.toUpperCase()} Plan ({selected.start_date} –{" "}
                      {selected.end_date})
                    </h2>
                    <small className="muted">
                      Status: <strong>{selected.status}</strong> · v{selected.plan_version} ·
                      Model {selected.scoring_model_version} · Hash{" "}
                      <code>{selected.source_state_hash.slice(0, 10)}</code>
                    </small>
                  </div>
                  <div style={{ display: "flex", gap: "0.5rem" }}>
                    <button type="button" className="btn" disabled={busy} onClick={() => void handleDownloadReport()}>
                      Download report
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={busy}
                      onClick={() => void handleRefresh()}
                    >
                      Check Freshness
                    </button>
                    {isReviewable && (
                      <>
                        <button
                          type="button"
                          className="btn btn-primary"
                          disabled={busy}
                          onClick={() => setConfirmDecision("approve")}
                        >
                          Approve Plan
                        </button>
                        <button
                          type="button"
                          className="btn"
                          disabled={busy}
                          onClick={() => setConfirmDecision("reject")}
                        >
                          Reject
                        </button>
                      </>
                    )}
                  </div>
                </div>

                {selected.status === "APPROVED" && (
                  <PlanningExecutionHistory key={selected.id} proposalId={selected.id} />
                )}
                {selected.status === "APPROVED" && (
                  <div className="alert-info" style={{ marginTop: "0.75rem" }}>
                    Historical Approved Plan (Immutable). Approved{" "}
                    {selected.approved_at ? new Date(selected.approved_at).toLocaleString() : ""}.
                    Plan approval authorizes the planning decision only — no tasks are executed.
                  </div>
                )}
                {(selected.is_stale || selected.status === "STALE") && (
                  <div className="alert-warning" style={{ marginTop: "0.75rem" }}>
                    Proposal is STALE: {selected.freshness_reason ?? "Source data changed."}{" "}
                    Generate a fresh proposal before approving.
                  </div>
                )}
                {selected.missing_information.length > 0 && (
                  <div className="alert-warning" style={{ marginTop: "0.75rem" }}>
                    <strong>Missing Information:</strong>{" "}
                    {selected.missing_information.map((m) => `${m.title} (${m.code})`).join("; ")}
                  </div>
                )}

                <p className="muted" style={{ marginTop: "0.75rem" }}>
                  Scheduled: {selected.capacity_summary.total_scheduled_hours ?? 0}h / Net
                  Available: {selected.capacity_summary.total_net_available_hours ?? "Unconfigured"}
                  h
                </p>
                <ReportJobControl key={selected.id} kind="planning" sourceId={selected.id} />

                {BUCKET_ORDER.map((bucket) => {
                  const bucketItems = selected.items.filter((it) => it.bucket === bucket);
                  if (bucketItems.length === 0) return null;
                  return (
                    <div key={bucket} style={{ marginTop: "1rem" }}>
                      <h4>
                        {bucket.replace("_", " ").toUpperCase()} ({bucketItems.length})
                      </h4>
                      {bucketItems.map((it) => (
                        <div
                          key={it.id}
                          style={{
                            border: "1px solid var(--border-color, #333)",
                            borderRadius: "6px",
                            padding: "0.6rem",
                            marginBottom: "0.5rem",
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between" }}>
                            <strong>
                              #{it.rank_position} {it.task_title || "(Untitled Task)"}
                            </strong>
                            <span>
                              Score {it.priority_score.toFixed(1)} · {it.domain} ·{" "}
                              {it.estimated_hours !== null ? `${it.estimated_hours}h` : "No estimate"}{" "}
                              · {it.scheduled_date ?? "Unscheduled"}
                            </span>
                          </div>
                          {it.explanation.deadline_and_dependency_note && (
                            <div className="muted" style={{ fontSize: "0.85rem" }}>
                              {it.explanation.deadline_and_dependency_note}
                            </div>
                          )}
                          {it.blocker_reasons.length > 0 && (
                            <div className="alert-error" style={{ marginTop: "0.25rem" }}>
                              Blocked: {it.blocker_reasons.join("; ")}
                            </div>
                          )}
                          {isReviewable && it.scheduled_date !== null && (
                            <button
                              type="button"
                              className="btn"
                              style={{ marginTop: "0.35rem" }}
                              disabled={busy}
                              onClick={() => void handleExclude(it.id)}
                            >
                              Exclude from Plan
                            </button>
                          )}
                        </div>
                      ))}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}

      <ReportJobHistory />

      <ConfirmDialog
        open={confirmDecision !== null}
        title={confirmDecision === "approve" ? "Approve Planning Proposal" : "Reject Planning Proposal"}
        message={
          confirmDecision === "approve"
            ? "Approving saves this immutable planning snapshot only. No tasks will be executed automatically."
            : "Rejecting marks this proposal as REJECTED and cannot be undone."
        }
        confirmLabel={confirmDecision === "approve" ? "Approve Plan" : "Reject Plan"}
        onConfirm={() => void handleDecision()}
        onCancel={() => setConfirmDecision(null)}
      />
    </div>
  );
}
