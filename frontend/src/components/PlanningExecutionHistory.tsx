import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { PlanningExecutionBatch } from "../api/types";
import { ConfirmDialog } from "./ConfirmDialog";
import { ResolveExecutionDialog } from "./ResolveExecutionDialog";
import { downloadReport } from "../utils/downloadReport";
import { ReportJobControl } from "./ReportJobControl";

type Command =
  | { kind: "prepare" }
  | { kind: "run"; batchId: string }
  | { kind: "cancel"; batchId: string }
  | { kind: "reconcile"; batchId: string }
  | { kind: "decision"; batchId: string; approvalId: string; decision: "approve" | "reject" }
  | { kind: "retry"; batchId: string; itemId: string };

export function PlanningExecutionHistory({ proposalId }: { proposalId: string }) {
  const [batches, setBatches] = useState<PlanningExecutionBatch[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [command, setCommand] = useState<Command | null>(null);
  const [busy, setBusy] = useState(false);
  const [more, setMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [resolution, setResolution] = useState<{ batchId: string; itemId: string } | null>(null);
  const moreRequest = useRef<AbortController | null>(null);
  const keys = useRef(new Map<string, string>());

  useEffect(() => {
    const controller = new AbortController();
    moreRequest.current?.abort();
    setLoadingMore(false);
    setLoading(true);
    setError(null);
    async function load() {
      try {
        const result = await api.listPlanningExecutions(proposalId, controller.signal);
        if (!controller.signal.aborted) {
          setBatches(result);
          setMore(result.length === 20);
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Failed to load execution history.");
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => {
      controller.abort();
      moreRequest.current?.abort();
    };
  }, [proposalId, refresh]);

  async function loadMore() {
    const controller = new AbortController();
    moreRequest.current?.abort();
    moreRequest.current = controller;
    setLoadingMore(true);
    try {
      const result = await api.listPlanningExecutions(proposalId, controller.signal, batches.length);
      if (controller.signal.aborted) return;
      setBatches((previous) => [...previous, ...result.filter((item) => !previous.some((p) => p.id === item.id))]);
      setMore(result.length === 20);
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Failed to load more history.");
    } finally {
      if (!controller.signal.aborted) setLoadingMore(false);
    }
  }

  async function executeCommand() {
    if (!command) return;
    setBusy(true);
    setActionError(null);
    const keyName = command.kind === "prepare" ? `prepare:${proposalId}`
      : command.kind === "retry" ? `retry:${command.itemId}` : "";
    let key = keys.current.get(keyName);
    if (keyName && !key) {
      key = crypto.randomUUID();
      keys.current.set(keyName, key);
    }
    try {
      if (command.kind === "prepare") await api.preparePlanningExecution(proposalId, key!);
      else if (command.kind === "run") await api.runPlanningExecution(command.batchId);
      else if (command.kind === "cancel") await api.cancelPlanningExecution(command.batchId);
      else if (command.kind === "reconcile") await api.reconcilePlanningExecution(command.batchId);
      else if (command.kind === "decision") await api.decidePlanningExecutionApproval(command.batchId, command.approvalId, command.decision);
      else await api.retryPlanningExecution(command.batchId, command.itemId, key!);
      if (keyName) keys.current.delete(keyName);
      setCommand(null);
      setRefresh((n) => n + 1);
    } catch (err) {
      setCommand(null);
      setActionError(err instanceof Error ? err.message : "Execution action failed.");
    } finally {
      setBusy(false);
    }
  }

  async function downloadExecutionReport(batchId: string) {
    setActionError(null);
    try {
      downloadReport(await api.getExecutionReport(batchId));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to download execution report.");
    }
  }

  return (
    <section className="card" style={{ marginTop: "0.75rem" }} aria-label="Execution history">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h3>Execution history</h3>
        <div style={{ display: "flex", gap: "0.5rem" }}>
          <button type="button" className="btn" disabled={busy || loading} onClick={() => setCommand({ kind: "prepare" })}>
            Prepare execution
          </button>
          <button type="button" className="btn" disabled={loading || busy} onClick={() => setRefresh((n) => n + 1)}>
            Refresh
          </button>
        </div>
      </div>
      {loading && <p className="muted">Loading execution history...</p>}
      {error && <p className="alert-error" role="alert">{error}</p>}
      {actionError && <p className="alert-error" role="alert">{actionError}</p>}
      {!loading && !error && batches.length === 0 && <p className="muted">No execution batches yet.</p>}
      {!loading && !error && batches.map((batch) => (
        <details key={batch.id} style={{ marginTop: "0.5rem" }}>
          <summary>
            {batch.status.replaceAll("_", " ")} · {batch.total_items} items · {new Date(batch.created_at).toLocaleString()}
          </summary>
          <p className="muted">Batch {batch.id} · {batch.eligible_items} eligible · {batch.blocked_items} blocked</p>
          <div style={{ display: "flex", gap: "0.5rem" }}>
            <button type="button" className="btn" onClick={() => void downloadExecutionReport(batch.id)}>
              Download execution report
            </button>
            {(batch.status === "AUTHORIZED" || batch.status === "RUNNING") && (
              <button type="button" className="btn btn-primary" disabled={busy} onClick={() => setCommand({ kind: "run", batchId: batch.id })}>
                Run next chunk
              </button>
            )}
            {["PREPARED", "AWAITING_AUTHORIZATION", "AUTHORIZED", "RUNNING"].includes(batch.status) && (
              <button type="button" className="btn" disabled={busy} onClick={() => setCommand({ kind: "cancel", batchId: batch.id })}>
                Cancel batch
              </button>
            )}
            {batch.items.some((item) => item.execution_status === "VERIFIED" && item.milestone_id !== null) && (
              <button type="button" className="btn" disabled={busy} onClick={() => setCommand({ kind: "reconcile", batchId: batch.id })}>
                Submit verified evidence
              </button>
            )}
          </div>
          <ReportJobControl kind="execution" sourceId={batch.id} />
          {batch.failure_reason && <p className="alert-warning">{batch.failure_reason}</p>}
          <ul>
            {batch.items.map((item) => (
              <li key={item.id}>
                <strong>{item.execution_status.replaceAll("_", " ")}</strong>
                {" · "}Outcome {item.execution_outcome.replaceAll("_", " ")}
                {" · "}Verification {item.verification_outcome.replaceAll("_", " ")}
                {" · "}Attempt {item.attempt_number}
                {item.evidence_submitted && " · Evidence submitted"}
                {item.blocker_reason && <p className="muted">{item.blocker_reason}</p>}
                {item.execution_status === "OUTCOME_UNCERTAIN" && (
                  <button type="button" className="btn" disabled={busy}
                    onClick={() => setResolution({ batchId: batch.id, itemId: item.id })}>
                    Resolve outcome
                  </button>
                )}
                {item.pending_approval_id && (
                  <div>
                    {item.pending_approval && <p className="muted">
                      {item.pending_approval.reason} · {item.pending_approval.capability} · {item.pending_approval.risk_class}
                      {" · "}Payload <code>{item.pending_approval.payload_hash}</code>
                    </p>}
                    <div style={{ display: "flex", gap: "0.5rem" }}>
                    {(["approve", "reject"] as const).map((decision) => (
                      <button key={decision} type="button" className="btn" disabled={busy}
                        onClick={() => setCommand({ kind: "decision", batchId: batch.id, approvalId: item.pending_approval_id!, decision })}>
                        {decision === "approve" ? "Approve step" : "Reject step"}
                      </button>
                    ))}
                    </div>
                  </div>
                )}
                {item.execution_status === "FAILED" && item.execution_outcome === "NOT_EXECUTED" && (
                  <button type="button" className="btn" disabled={busy} onClick={() => setCommand({ kind: "retry", batchId: batch.id, itemId: item.id })}>
                    Create retry batch
                  </button>
                )}
              </li>
            ))}
          </ul>
        </details>
      ))}
      {!loading && !error && more && (
        <button type="button" className="btn" disabled={loadingMore} onClick={() => void loadMore()}>
          {loadingMore ? "Loading..." : "Load more"}
        </button>
      )}
      <ConfirmDialog
        open={command !== null}
        title={command?.kind === "prepare" ? "Prepare execution" : command?.kind === "run" ? "Run execution chunk" : command?.kind === "cancel" ? "Cancel execution batch" : command?.kind === "reconcile" ? "Submit verified evidence" : command?.kind === "decision" ? "Decide step approval" : "Create retry batch"}
        message={command?.kind === "prepare" ? "Create an execution batch for this approved plan?" : command?.kind === "run" ? "Run up to five ready items in this batch?" : command?.kind === "cancel" ? "Cancel unstarted items in this batch?" : command?.kind === "reconcile" ? "Submit verified evidence to linked milestones for review?" : command?.kind === "decision" ? `${command.decision === "approve" ? "Approve" : "Reject"} this step?` : "Create a new batch for this failed item?"}
        confirmLabel="Confirm"
        busy={busy}
        onConfirm={() => void executeCommand()}
        onCancel={() => { if (!busy) setCommand(null); }}
      />
      {resolution && <ResolveExecutionDialog {...resolution}
        onClose={() => setResolution(null)}
        onResolved={() => { setResolution(null); setRefresh((n) => n + 1); }} />}
    </section>
  );
}
