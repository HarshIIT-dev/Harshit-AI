import type { ReactNode } from "react";
import type { UserProfile } from "../api/types";

export type NavPage =
  | "dashboard"
  | "domains"
  | "planning"
  | "workflows"
  | "personal-context"
  | "memory"
  | "goals"
  | "projects"
  | "tasks"
  | "activity"
  | "settings";

interface LayoutProps {
  user: UserProfile;
  currentPage: NavPage;
  theme: "dark" | "light";
  onNavigate: (page: NavPage) => void;
  onToggleTheme: () => void;
  onLogout: () => void;
  children: ReactNode;
}

const NAV_ITEMS: Array<{ id: NavPage; label: string }> = [
  { id: "dashboard", label: "Dashboard" },
  { id: "domains", label: "Domains" },
  { id: "planning", label: "Planning" },
  { id: "workflows", label: "Workflows" },
  { id: "personal-context", label: "Personal Context" },
  { id: "memory", label: "Memory" },
  { id: "goals", label: "Goals" },
  { id: "projects", label: "Projects" },
  { id: "tasks", label: "Tasks" },
  { id: "activity", label: "Activity" },
  { id: "settings", label: "Settings & Profile" },
];

export function Layout({
  user,
  currentPage,
  theme,
  onNavigate,
  onToggleTheme,
  onLogout,
  children,
}: LayoutProps) {
  return (
    <div className="app-shell">
      <aside className="sidebar" aria-label="Primary navigation">
        <div>
          <div className="brand">
            PAIOS
            <span className="brand-sub">Personal AI OS</span>
          </div>
        </div>

        <nav className="nav-list">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-btn${currentPage === item.id ? " active" : ""}`}
              onClick={() => onNavigate(item.id)}
              aria-current={currentPage === item.id ? "page" : undefined}
            >
              {item.label}
            </button>
          ))}
        </nav>

        <div style={{ borderTop: "1px solid var(--border)", paddingTop: "1rem" }}>
          <div style={{ fontWeight: 600, fontSize: "0.9rem" }}>{user.display_name}</div>
          <div className="muted" style={{ marginBottom: "0.75rem", wordBreak: "break-all" }}>
            {user.email}
          </div>
          <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
            <button type="button" className="btn btn-sm" onClick={onToggleTheme}>
              {theme === "dark" ? "Light theme" : "Dark theme"}
            </button>
            <button type="button" className="btn btn-sm" onClick={onLogout}>
              Sign out
            </button>
          </div>
        </div>
      </aside>

      <main className="main-area">{children}</main>
    </div>
  );
}
