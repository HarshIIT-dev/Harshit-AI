import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { ReportJob, ReportKind } from "../api/types";
import { downloadReport } from "../utils/downloadReport";

export function ReportJobHistory() {
  const [jobs, setJobs] = useState<ReportJob[]>([]);
  const [kindFilter, setKindFilter] = useState<ReportKind | "all">("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    async function load() {
      try {
        const result = await api.listReportJobs(
          kindFilter === "all" ? { limit: 20 } : { kind: kindFilter, limit: 20 },
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setJobs(result);
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Could not load report job history.");
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [kindFilter, refresh]);

  const hasQueued = jobs.some((j) => j.status === "QUEUED");

  useEffect(() => {
    if (!hasQueued) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const result = await api.listReportJobs(
          kindFilter === "all" ? { limit: 20 } : { kind: kindFilter, limit: 20 },
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setJobs(result);
        }
      } catch {
        // Keep existing state on transient poll errors; manual refresh remains available.
      }
    }, 2000);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [hasQueued, kindFilter, jobs]);

  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
        <h3>Report job history</h3>
        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
          <label>
            <span className="sr-only">Filter report jobs by kind</span>
            <select
              aria-label="Filter report jobs by kind"
              value={kindFilter}
              onChange={(e) => setKindFilter(e.target.value as ReportKind | "all")}
            >
              <option value="all">All kinds</option>
              <option value="planning">Planning</option>
              <option value="execution">Execution</option>
            </select>
          </label>
          <button type="button" className="btn" onClick={() => setRefresh((n) => n + 1)}>
            Refresh jobs
          </button>
        </div>
      </div>

      {loading && <p className="muted">Loading report jobs...</p>}
      {error && <p role="alert" className="alert-error">{error}</p>}
      {!loading && !error && jobs.length === 0 && (
        <p className="muted">No report jobs queued yet.</p>
      )}

      {jobs.length > 0 && (
        <div style={{ display: "grid", gap: "0.5rem", marginTop: "0.5rem" }}>
          {jobs.map((job) => (
            <div
              key={job.id}
              style={{
                border: "1px solid var(--border-color, #333)",
                borderRadius: "6px",
                padding: "0.6rem",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: "0.75rem",
              }}
            >
              <div>
                <strong>{job.kind.toUpperCase()}</strong>{" "}
                <span className="badge">{job.status}</span>
                <div className="muted" style={{ fontSize: "0.85rem" }}>
                  Source: {job.source_id}
                </div>
                {job.status === "FAILED" && (
                  <div role="alert" className="alert-error" style={{ fontSize: "0.85rem" }}>
                    {job.error_message ?? "Report generation failed."}
                  </div>
                )}
              </div>
              <div>
                {job.status === "COMPLETED" && job.filename && job.markdown !== null && (
                  <button
                    type="button"
                    className="btn"
                    onClick={() =>
                      downloadReport({
                        filename: job.filename!,
                        markdown: job.markdown!,
                        media_type: "text/markdown",
                      })
                    }
                  >
                    Download report
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
