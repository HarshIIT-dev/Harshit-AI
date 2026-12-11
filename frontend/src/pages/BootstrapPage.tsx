import { useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type { UserProfile } from "../api/types";

interface BootstrapPageProps {
  bootstrapEnabled: boolean;
  onSuccess: (user: UserProfile) => void;
}

export function BootstrapPage({ bootstrapEnabled, onSuccess }: BootstrapPageProps) {
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [bootstrapSecret, setBootstrapSecret] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);

    if (password.length < 12) {
      setError("Password must be at least 12 characters.");
      return;
    }
    if (password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    setSubmitting(true);
    try {
      const response = await api.bootstrap({
        email,
        display_name: displayName,
        password,
        bootstrap_secret: bootstrapSecret.trim() || undefined,
      });
      onSuccess(response.user);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to initialize owner account.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="auth-container">
      <div className="card">
        <h1 style={{ marginTop: 0 }}>PAIOS First-Run Setup</h1>
        <p className="muted">
          Create the single owner account for this PAIOS instance. This setup runs only once.
        </p>

        {!bootstrapEnabled && (
          <div className="alert-error">
            Web bootstrap is disabled by server configuration. Use the local CLI{" "}
            <code>python -m app.cli bootstrap</code>.
          </div>
        )}

        {error && <div className="alert-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <div className="field">
            <label htmlFor="bootstrap-name">Display name</label>
            <input
              id="bootstrap-name"
              className="input"
              type="text"
              required
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="Your name"
            />
          </div>

          <div className="field">
            <label htmlFor="bootstrap-email">Email</label>
            <input
              id="bootstrap-email"
              className="input"
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
            />
          </div>

          <div className="field">
            <label htmlFor="bootstrap-password">Password (min 12 characters)</label>
            <input
              id="bootstrap-password"
              className="input"
              type="password"
              required
              minLength={12}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="bootstrap-confirm">Confirm password</label>
            <input
              id="bootstrap-confirm"
              className="input"
              type="password"
              required
              minLength={12}
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="bootstrap-secret">Bootstrap secret (if configured on server)</label>
            <input
              id="bootstrap-secret"
              className="input"
              type="password"
              value={bootstrapSecret}
              onChange={(e) => setBootstrapSecret(e.target.value)}
              placeholder="Optional"
            />
          </div>

          <button
            type="submit"
            className="btn btn-primary"
            style={{ width: "100%" }}
            disabled={submitting || !bootstrapEnabled}
          >
            {submitting ? "Creating owner account..." : "Initialize PAIOS"}
          </button>
        </form>
      </div>
    </div>
  );
}
