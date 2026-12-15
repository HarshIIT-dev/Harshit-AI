import { useCallback, useEffect, useState } from "react";
import { ApiError, api, setUnauthorizedHandler } from "./api/client";
import type { UserProfile } from "./api/types";
import { Layout } from "./components/Layout";
import type { NavPage } from "./components/Layout";
import { ActivityPage } from "./pages/ActivityPage";
import { BootstrapPage } from "./pages/BootstrapPage";
import { DashboardPage } from "./pages/DashboardPage";
import { DomainsPage } from "./pages/DomainsPage";
import { PlanningPage } from "./pages/PlanningPage";
import { GoalsPage } from "./pages/GoalsPage";
import { LoginPage } from "./pages/LoginPage";
import { MemoryPage } from "./pages/MemoryPage";
import { PersonalContextPage } from "./pages/PersonalContextPage";
import { ProjectsPage } from "./pages/ProjectsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { TasksPage } from "./pages/TasksPage";
import { WorkflowsPage } from "./pages/WorkflowsPage";

type AppState =
  | { kind: "loading" }
  | { kind: "bootstrap"; bootstrapEnabled: boolean }
  | { kind: "login" }
  | { kind: "authenticated"; user: UserProfile }
  | { kind: "error"; message: string };

export function App() {
  const [state, setState] = useState<AppState>({ kind: "loading" });
  const [currentPage, setCurrentPage] = useState<NavPage>("dashboard");
  const [theme, setTheme] = useState<"dark" | "light">(() => {
    const saved =
      typeof localStorage !== "undefined" && typeof localStorage.getItem === "function"
        ? localStorage.getItem("paios_theme")
        : null;
    return saved === "light" ? "light" : "dark";
  });

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    if (typeof localStorage !== "undefined" && typeof localStorage.setItem === "function") {
      localStorage.setItem("paios_theme", theme);
    }
  }, [theme]);

  const initializeAuth = useCallback(async () => {
    setState({ kind: "loading" });
    try {
      const authStatus = await api.getAuthStatus();
      if (!authStatus.initialized) {
        setState({ kind: "bootstrap", bootstrapEnabled: authStatus.bootstrap_enabled });
        return;
      }
      try {
        const user = await api.getMe();
        setState({ kind: "authenticated", user });
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setState({ kind: "login" });
          return;
        }
        throw err;
      }
    } catch (err) {
      setState({
        kind: "error",
        message:
          err instanceof ApiError
            ? err.message
            : "Unable to reach PAIOS backend. Verify the API server is running.",
      });
    }
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setState((prev) => (prev.kind === "authenticated" ? { kind: "login" } : prev));
    });
    return () => setUnauthorizedHandler(null);
  }, []);

  useEffect(() => {
    void initializeAuth();
  }, [initializeAuth]);

  function toggleTheme() {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  }

  async function handleLogout() {
    try {
      await api.logout();
    } finally {
      setCurrentPage("dashboard");
      setState({ kind: "login" });
    }
  }

  if (state.kind === "loading") {
    return (
      <div className="auth-container">
        <div className="card">
          <p className="muted" style={{ margin: 0 }}>
            Loading PAIOS...
          </p>
        </div>
      </div>
    );
  }

  if (state.kind === "error") {
    return (
      <div className="auth-container">
        <div className="card">
          <h1 style={{ marginTop: 0 }}>Connection Error</h1>
          <div className="alert-error">{state.message}</div>
          <button type="button" className="btn btn-primary" onClick={() => void initializeAuth()}>
            Retry
          </button>
        </div>
      </div>
    );
  }

  if (state.kind === "bootstrap") {
    return (
      <BootstrapPage
        bootstrapEnabled={state.bootstrapEnabled}
        onSuccess={(user) => setState({ kind: "authenticated", user })}
      />
    );
  }

  if (state.kind === "login") {
    return <LoginPage onSuccess={(user) => setState({ kind: "authenticated", user })} />;
  }

  return (
    <Layout
      user={state.user}
      currentPage={currentPage}
      theme={theme}
      onNavigate={setCurrentPage}
      onToggleTheme={toggleTheme}
      onLogout={() => void handleLogout()}
    >
      {currentPage === "dashboard" && (
        <DashboardPage user={state.user} onNavigate={setCurrentPage} />
      )}
      {currentPage === "domains" && <DomainsPage />}
      {currentPage === "planning" && <PlanningPage />}
      {currentPage === "workflows" && <WorkflowsPage />}
      {currentPage === "personal-context" && <PersonalContextPage />}
      {currentPage === "memory" && <MemoryPage />}
      {currentPage === "goals" && <GoalsPage />}
      {currentPage === "projects" && <ProjectsPage />}
      {currentPage === "tasks" && <TasksPage />}
      {currentPage === "activity" && <ActivityPage />}
      {currentPage === "settings" && (
        <SettingsPage
          user={state.user}
          theme={theme}
          onToggleTheme={toggleTheme}
          onUserUpdated={(user) => setState({ kind: "authenticated", user })}
        />
      )}
    </Layout>
  );
}
