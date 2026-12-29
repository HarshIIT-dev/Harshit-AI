import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type { ProviderStatus, SystemUsageSummary, UserProfile } from "../api/types";
import { downloadReport } from "../utils/downloadReport";

interface SettingsPageProps {
  user: UserProfile;
  theme: "dark" | "light";
  onToggleTheme: () => void;
  onUserUpdated: (user: UserProfile) => void;
}

export function SettingsPage({
  user,
  theme,
  onToggleTheme,
  onUserUpdated,
}: SettingsPageProps) {
  const [displayName, setDisplayName] = useState(user.display_name);
  const [principlesText, setPrinciplesText] = useState(user.identity_principles.join("\n"));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedMessage, setSavedMessage] = useState<string | null>(null);
  const [providerStatus, setProviderStatus] = useState<ProviderStatus | null>(null);
  const [usageSummary, setUsageSummary] = useState<SystemUsageSummary | null>(null);
  const [testingProvider, setTestingProvider] = useState(false);
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    void api
      .getProviderStatus()
      .then(setProviderStatus)
      .catch(() => {
        // non-blocking status fetch
      });
    void api
      .getSystemUsage()
      .then(setUsageSummary)
      .catch(() => {
        // non-blocking usage fetch
      });
  }, []);

  async function handleTestProvider() {
    setTestingProvider(true);
    setError(null);
    try {
      const updated = await api.testProviderConnection();
      setProviderStatus(updated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to test model provider.");
    } finally {
      setTestingProvider(false);
    }
  }

  async function handleExportData() {
    setExporting(true);
    setError(null);
    try {
      const data = await api.exportOwnerData();
      downloadReport({
        filename: `paios-export-${new Date().toISOString().slice(0, 10)}.json`,
        markdown: JSON.stringify(data, null, 2),
        media_type: "application/json",
      });
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to export owner data.");
    } finally {
      setExporting(false);
    }
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    setSavedMessage(null);
    try {
      const principles = principlesText
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean);
      const updated = await api.updateMe({
        display_name: displayName,
        identity_principles: principles,
        preferences: { ...user.preferences, theme },
      });
      onUserUpdated(updated);
      setSavedMessage("Profile and identity principles saved.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save profile.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Settings &amp; Profile</h1>
          <p className="muted" style={{ margin: "0.25rem 0 0" }}>
            Manage your explicit PAIOS identity principles and interface preferences.
          </p>
        </div>
      </div>

      {error && <div className="alert-error">{error}</div>}
      {savedMessage && <div className="alert-success">{savedMessage}</div>}

      <div className="grid-two">
        <section className="card">
          <h2 style={{ marginTop: 0 }}>Account &amp; Identity</h2>
          <form onSubmit={handleSubmit}>
            <div className="field">
              <label htmlFor="profile-email">Email</label>
              <input id="profile-email" className="input" value={user.email} disabled />
            </div>

            <div className="field">
              <label htmlFor="profile-name">Display Name</label>
              <input
                id="profile-name"
                className="input"
                required
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
              />
            </div>

            <div className="field">
              <label htmlFor="profile-principles">
                Operating Principles (one per line)
              </label>
              <textarea
                id="profile-principles"
                className="textarea"
                style={{ minHeight: "140px" }}
                value={principlesText}
                onChange={(e) => setPrinciplesText(e.target.value)}
              />
            </div>

            <button type="submit" className="btn btn-primary" disabled={saving}>
              {saving ? "Saving..." : "Save Profile"}
            </button>
          </form>
        </section>

        <section className="card">
          <h2 style={{ marginTop: 0 }}>Appearance</h2>
          <p className="muted">
            Current theme: <strong>{theme}</strong>
          </p>
          <button type="button" className="btn" onClick={onToggleTheme}>
            Switch to {theme === "dark" ? "light" : "dark"} theme
          </button>

          <hr style={{ borderColor: "var(--border)", margin: "1.5rem 0" }} />

          <h2 style={{ marginTop: 0 }}>Model Provider</h2>
          {!providerStatus ? (
            <p className="muted">Loading provider status...</p>
          ) : (
            <div>
              <p className="muted" style={{ marginBottom: "0.4rem" }}>
                Provider: <strong>{providerStatus.provider}</strong> ({providerStatus.model})
              </p>
              <p className="muted" style={{ marginTop: 0, marginBottom: "0.75rem" }}>
                Configuration:{" "}
                <span className={providerStatus.configured ? "badge badge-success" : "badge badge-danger"}>
                  {providerStatus.configured ? "Complete" : "Incomplete"}
                </span>
              </p>
              {providerStatus.last_test_message && (
                <p
                  className={providerStatus.last_test_ok ? "alert-success" : "alert-error"}
                  style={{ fontSize: "0.85rem" }}
                >
                  {providerStatus.last_test_message}
                </p>
              )}
              <button
                type="button"
                className="btn btn-sm"
                disabled={testingProvider}
                onClick={() => void handleTestProvider()}
              >
                {testingProvider ? "Testing connection..." : "Test Connection"}
              </button>
            </div>
          )}

          {usageSummary && (
            <div style={{ marginTop: "1rem", borderTop: "1px solid var(--border-color, #333)", paddingTop: "0.75rem" }}>
              <h3 style={{ fontSize: "1rem", marginBottom: "0.4rem" }}>Usage & Observability</h3>
              <p className="muted" style={{ fontSize: "0.85rem" }}>
                Agent runs: <strong>{usageSummary.total_agent_runs}</strong> (
                {usageSummary.completed_agent_runs} completed, {usageSummary.failed_agent_runs} failed)
              </p>
              <p className="muted" style={{ fontSize: "0.85rem" }}>
                Tokens: <strong>{usageSummary.total_tokens}</strong> (prompt{" "}
                {usageSummary.total_prompt_tokens} / completion {usageSummary.total_completion_tokens})
                {usageSummary.avg_latency_ms !== null && (
                  <> · Avg latency: <strong>{usageSummary.avg_latency_ms} ms</strong></>
                )}
              </p>
              <p className="muted" style={{ fontSize: "0.85rem" }}>
                Execution batches: <strong>{usageSummary.execution_batches_total}</strong> (
                {usageSummary.execution_batches_succeeded} succeeded) · Report jobs:{" "}
                {usageSummary.report_jobs_queued} queued / {usageSummary.report_jobs_completed}{" "}
                completed / {usageSummary.report_jobs_failed} failed
              </p>
            </div>
          )}

          <div style={{ marginTop: "1rem", borderTop: "1px solid var(--border-color, #333)", paddingTop: "0.75rem" }}>
            <h3 style={{ fontSize: "1rem", marginBottom: "0.4rem" }}>Data Portability & Backup</h3>
            <p className="muted" style={{ fontSize: "0.85rem" }}>
              Download an owner-scoped, secret-free JSON export of your profile, goals, projects,
              tasks, memories, workflows, and plans.
            </p>
            <button
              type="button"
              className="btn btn-sm"
              disabled={exporting}
              onClick={() => void handleExportData()}
            >
              {exporting ? "Exporting..." : "Export My Data (JSON)"}
            </button>
          </div>
        </section>
      </div>
    </div>
  );
}
