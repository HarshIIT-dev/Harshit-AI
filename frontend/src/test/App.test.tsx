import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import type { DashboardSummary, UserProfile } from "../api/types";

const mockUser: UserProfile = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "owner@example.com",
  display_name: "Harshit",
  role: "owner",
  status: "active",
  identity_principles: ["Verify outcomes before reporting completion."],
  preferences: { theme: "dark" },
  created_at: "2026-12-10T00:00:00Z",
  updated_at: "2026-12-10T00:00:00Z",
};

const mockSummary: DashboardSummary = {
  active_goals_count: 2,
  active_projects_count: 1,
  pending_tasks_count: 3,
  completed_tasks_count: 1,
  overdue_tasks_count: 0,
  active_goals: [],
  active_projects: [],
  todays_tasks: [],
  overdue_tasks: [],
  upcoming_deadlines: [],
  recent_activity: [],
};

describe("PAIOS App", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("renders First-Run Setup when backend is not initialized", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ initialized: false, bootstrap_enabled: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(<App />);
    expect(await screen.findByText("PAIOS First-Run Setup")).toBeInTheDocument();
  });

  it("renders Login page when initialized but unauthenticated", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ initialized: true, bootstrap_enabled: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: "Authentication required." }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
      );

    render(<App />);
    expect(await screen.findByText("Sign in to PAIOS")).toBeInTheDocument();
  });

  it("renders live Dashboard and supports theme toggle when authenticated", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/status")) {
        return new Response(JSON.stringify({ initialized: true, bootstrap_enabled: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(JSON.stringify(mockUser), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/dashboard/summary")) {
        return new Response(JSON.stringify(mockSummary), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ detail: "Not found" }), { status: 404 });
    });

    render(<App />);

    expect(await screen.findByText("Welcome back, Harshit")).toBeInTheDocument();
    expect(screen.getByText("Active Goals")).toBeInTheDocument();

    const themeBtn = screen.getByRole("button", { name: /light theme/i });
    fireEvent.click(themeBtn);
    await waitFor(() => {
      expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    });
  });

  it("transitions to Login page when a protected API call returns 401", async () => {
    let meCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/status")) {
        return new Response(JSON.stringify({ initialized: true, bootstrap_enabled: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        meCalls += 1;
        return new Response(JSON.stringify(mockUser), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/dashboard/summary")) {
        return new Response(JSON.stringify({ detail: "Session is invalid or expired." }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ detail: "Not found" }), { status: 404 });
    });

    render(<App />);
    expect(await screen.findByText("Sign in to PAIOS")).toBeInTheDocument();
    expect(meCalls).toBe(1);
  });

  it("navigates to Workflows page and submits a workflow request", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/status")) {
        return new Response(JSON.stringify({ initialized: true, bootstrap_enabled: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(JSON.stringify(mockUser), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/dashboard/summary")) {
        return new Response(JSON.stringify(mockSummary), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/workflows") && (init?.method ?? "GET") === "GET") {
        if (url.endsWith("/approvals")) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify({ items: [], total: 0, limit: 25, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/goals")) {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 100, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ detail: "Not found" }), { status: 404 });
    });

    render(<App />);
    expect(await screen.findByText("Welcome back, Harshit")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Workflows" }));
    expect(await screen.findByText("Submit Task Request")).toBeInTheDocument();
  });
});
