import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type {
  ExecutionBudgets,
  ExecutionPauseState,
  ProviderStatus,
  SystemUsageSummary,
  ToolControlItem,
  UserProfile,
} from "../api/types";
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
  const [pauseState, setPauseState] = useState<ExecutionPauseState | null>(null);
  const [toolControls, setToolControls] = useState<ToolControlItem[]>([]);
  const [budgets, setBudgets] = useState<ExecutionBudgets | null>(null);
  const [maxBatchInput, setMaxBatchInput] = useState("50");
  const [maxChunkInput, setMaxChunkInput] = useState("10");
  const [dailyTokenInput, setDailyTokenInput] = useState("");
  const [savingBudgets, setSavingBudgets] = useState(false);
  const [testingProvider, setTestingProvider] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [togglingPause, setTogglingPause] = useState(false);
  const [togglingTool, setTogglingTool] = useState<string | null>(null);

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
    void api
      .getExecutionPause()
      .then(setPauseState)
      .catch(() => {
        // non-blocking pause state fetch
      });
    void api
      .getToolControls()
      .then(setToolControls)
      .catch(() => {
        // non-blocking tool controls fetch
      });
    void api
      .getBudgets()
      .then((b) => {
        setBudgets(b);
        setMaxBatchInput(String(b.max_batch_items));
        setMaxChunkInput(String(b.max_chunk_items));
        setDailyTokenInput(b.daily_token_budget !== null ? String(b.daily_token_budget) : "");
      })
      .catch(() => {
        // non-blocking budgets fetch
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

  async function handleSaveBudgets() {
    setSavingBudgets(true);
    setError(null);
    try {
      const updated = await api.updateBudgets({
        max_batch_items: Number(maxBatchInput),
        max_chunk_items: Number(maxChunkInput),
        daily_token_budget: dailyTokenInput.trim() ? Number(dailyTokenInput) : null,
      });
      setBudgets(updated);
      setMaxBatchInput(String(updated.max_batch_items));
      setMaxChunkInput(String(updated.max_chunk_items));
      setDailyTokenInput(
        updated.daily_token_budget !== null ? String(updated.daily_token_budget) : "",
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save execution budgets.");
    } finally {
      setSavingBudgets(false);
    }
  }

  async function handleToggleTool(toolName: string, currentlyEnabled: boolean) {
    setTogglingTool(toolName);
    setError(null);
    try {
      const updated = await api.setToolControl(toolName, !currentlyEnabled);
      setToolControls(updated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to update tool control.");
    } finally {
      setTogglingTool(null);
    }
  }

  async function handleToggleExecutionPause() {
    if (!pauseState) return;
    setTogglingPause(true);
    setError(null);
    try {
      const updated = await api.setExecutionPause(
        !pauseState.paused,
        !pauseState.paused ? "Owner manual safety pause." : undefined,
      );
      setPauseState(updated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to update execution pause state.");
    } finally {
      setTogglingPause(false);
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

          {pauseState && (
            <div style={{ marginTop: "1rem", borderTop: "1px solid var(--border-color, #333)", paddingTop: "0.75rem" }}>
              <h3 style={{ fontSize: "1rem", marginBottom: "0.4rem" }}>Operational Safety Controls</h3>
              <p className="muted" style={{ fontSize: "0.85rem" }}>
                Global execution switch:{" "}
                <strong className={pauseState.paused ? "alert-error" : "alert-success"}>
                  {pauseState.paused ? "PAUSED" : "ACTIVE"}
                </strong>
                {pauseState.reason && <> ({pauseState.reason})</>}
              </p>
              <button
                type="button"
                className="btn btn-sm"
                disabled={togglingPause}
                onClick={() => void handleToggleExecutionPause()}
              >
                {togglingPause
                  ? "Updating..."
                  : pauseState.paused
                    ? "Resume Execution"
                    : "Pause Execution"}
              </button>
              {toolControls.length > 0 && (
                <div style={{ marginTop: "0.75rem", display: "grid", gap: "0.35rem" }}>
                  <strong style={{ fontSize: "0.85rem" }}>Registered Tool Controls</strong>
                  {toolControls.map((tc) => (
                    <div
                      key={tc.tool_name}
                      style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: "0.85rem" }}
                    >
                      <span>
                        <code>{tc.tool_name}</code> —{" "}
                        <span className={tc.enabled ? "alert-success" : "alert-error"}>
                          {tc.enabled ? "Enabled" : "Disabled"}
                        </span>
                      </span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={togglingTool === tc.tool_name}
                        onClick={() => void handleToggleTool(tc.tool_name, tc.enabled)}
                      >
                        {tc.enabled ? `Disable ${tc.tool_name}` : `Enable ${tc.tool_name}`}
                      </button>
                    </div>
                  ))}
                </div>
              )}
              {budgets && (
                <div style={{ marginTop: "0.75rem", display: "grid", gap: "0.4rem" }}>
                  <strong style={{ fontSize: "0.85rem" }}>Execution Budgets</strong>
                  <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", alignItems: "end" }}>
                    <label style={{ fontSize: "0.8rem" }}>
                      Max Batch Items
                      <input
                        aria-label="Max Batch Items"
                        type="number"
                        min={1}
                        max={50}
                        value={maxBatchInput}
                        onChange={(e) => setMaxBatchInput(e.target.value)}
                        style={{ width: "5rem", marginLeft: "0.35rem" }}
                      />
                    </label>
                    <label style={{ fontSize: "0.8rem" }}>
                      Max Chunk Items
                      <input
                        aria-label="Max Chunk Items"
                        type="number"
                        min={1}
                        max={10}
                        value={maxChunkInput}
                        onChange={(e) => setMaxChunkInput(e.target.value)}
                        style={{ width: "5rem", marginLeft: "0.35rem" }}
                      />
                    </label>
                    <label style={{ fontSize: "0.8rem" }}>
                      Daily Token Budget
                      <input
                        aria-label="Daily Token Budget"
                        type="number"
                        min={100}
                        placeholder="Unlimited"
                        value={dailyTokenInput}
                        onChange={(e) => setDailyTokenInput(e.target.value)}
                        style={{ width: "7rem", marginLeft: "0.35rem" }}
                      />
                    </label>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={savingBudgets}
                      onClick={() => void handleSaveBudgets()}
                    >
                      {savingBudgets ? "Saving..." : "Save Budgets"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
