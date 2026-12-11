import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type { ProviderStatus, UserProfile } from "../api/types";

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
  const [testingProvider, setTestingProvider] = useState(false);

  useEffect(() => {
    void api
      .getProviderStatus()
      .then(setProviderStatus)
      .catch(() => {
        // non-blocking status fetch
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
        </section>
      </div>
    </div>
  );
}
