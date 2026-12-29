import { useState } from "react";
import { api } from "../api/client";
import type { ResolveUncertainRequest } from "../api/types";

export function ResolveExecutionDialog({ batchId, itemId, onClose, onResolved }: {
  batchId: string;
  itemId: string;
  onClose: () => void;
  onResolved: () => void;
}) {
  const [outcome, setOutcome] = useState<ResolveUncertainRequest["resolution_outcome"]>("STILL_UNKNOWN");
  const [evidenceType, setEvidenceType] = useState("");
  const [reference, setReference] = useState("");
  const [evidence, setEvidence] = useState("{}");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit() {
    setError(null);
    try {
      const parsed: unknown = JSON.parse(evidence);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("Evidence must be a JSON object.");
      }
      setBusy(true);
      await api.resolveUncertainPlanningExecution(batchId, itemId, {
        resolution_outcome: outcome, evidence_type: evidenceType, proof_ref: reference,
        evidence_json: parsed as Record<string, unknown>,
        ...(reason.trim() ? { supersession_reason: reason } : {}),
      });
      onResolved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Resolution failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Resolve uncertain outcome">
      <form className="card modal-card" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        <h3>Resolve uncertain outcome</h3>
        <p className="muted">Use existing evidence for this attempt. The server validates the supplied proof.</p>
        <label>Outcome<select value={outcome} onChange={(event) => setOutcome(event.target.value as typeof outcome)}>
          <option value="STILL_UNKNOWN">Still unknown</option>
          <option value="CONFIRMED_EXECUTED">Confirmed executed</option>
          <option value="CONFIRMED_NOT_EXECUTED">Confirmed not executed</option>
        </select></label>
        <label>Evidence type<input required maxLength={128} value={evidenceType} onChange={(event) => setEvidenceType(event.target.value)} /></label>
        <label>Proof reference<input required maxLength={256} value={reference} onChange={(event) => setReference(event.target.value)} /></label>
        <label>Evidence JSON<textarea required value={evidence} onChange={(event) => setEvidence(event.target.value)} /></label>
        <label>Supersession reason, if applicable<input maxLength={2000} value={reason} onChange={(event) => setReason(event.target.value)} /></label>
        {error && <p role="alert" className="alert-error">{error}</p>}
        <div style={{ display: "flex", gap: "0.5rem", marginTop: "1rem" }}>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Working..." : "Submit resolution"}</button>
        </div>
      </form>
    </div>
  );
}
