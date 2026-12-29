import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { ReportJob, ReportKind } from "../api/types";
import { downloadReport } from "../utils/downloadReport";

export function ReportJobControl({ kind, sourceId }: { kind: ReportKind; sourceId: string }) {
  const [job, setJob] = useState<ReportJob | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const jobId = job?.id;
  const status = job?.status;

  useEffect(() => {
    if (!jobId || status !== "QUEUED") return;
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const result = await api.getReportJob(jobId!, controller.signal);
        if (controller.signal.aborted) return;
        setJob(result);
        setError(null);
        if (result.status !== "QUEUED") return;
      } catch (err) {
        if (controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Could not check report status.");
      }
      timer = window.setTimeout(() => void poll(), 1500);
    }
    timer = window.setTimeout(() => void poll(), 1500);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [jobId, status]);

  async function queue() {
    setBusy(true);
    setError(null);
    try {
      setJob(await api.createReportJob(kind, sourceId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not queue report.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <button type="button" className="btn" disabled={busy || status === "QUEUED"} onClick={() => void queue()}>
        {busy ? "Queuing..." : "Queue report"}
      </button>
      {status === "QUEUED" && <span className="muted" role="status"> Report queued</span>}
      {job?.status === "COMPLETED" && job.filename && job.markdown !== null && (
        <button type="button" className="btn" onClick={() => downloadReport({
          filename: job.filename!, markdown: job.markdown!, media_type: "text/markdown",
        })}>Download ready report</button>
      )}
      {job?.status === "FAILED" && <span role="alert" className="alert-error"> {job.error_message ?? "Report failed."}</span>}
      {error && <span role="alert" className="alert-error"> {error}</span>}
    </div>
  );
}
