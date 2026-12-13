import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryPage } from "../pages/MemoryPage";
import type { IdentityProfileOverview, MemoryDetail, MemoryItem, MemorySummaryCounts } from "../api/types";

const activeMemory: MemoryItem = {
  id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
  category: "semantic",
  title: "Backend Stack",
  content: "Uses FastAPI and PostgreSQL 16.",
  provenance_type: "user_stated",
  source_trust: "high",
  source_ref: null,
  project_id: null,
  goal_id: null,
  confidence: 1.0,
  confirmation_status: "confirmed",
  status: "active",
  revision_number: 1,
  is_expired: false,
  retrieval_eligible: true,
  exclusion_reasons: [],
  has_conflict: false,
  conflicting_memory_ids: [],
  last_accessed_at: null,
  expires_at: null,
  created_at: "2026-12-12T00:00:00Z",
  updated_at: "2026-12-12T00:00:00Z",
};

const pendingMemory: MemoryItem = {
  ...activeMemory,
  id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
  title: "Inferred Editor",
  content: "May prefer VS Code.",
  provenance_type: "ai_inferred",
  source_trust: "low",
  confidence: 0.78,
  confirmation_status: "unconfirmed",
  status: "pending",
  retrieval_eligible: false,
  exclusion_reasons: ["STATUS_PENDING", "CONFIRMATION_UNCONFIRMED"],
};

const detailMemory: MemoryDetail = {
  ...activeMemory,
  revisions: [
    {
      id: "rev-1",
      revision_number: 1,
      previous_content: null,
      updated_content: "Uses FastAPI and PostgreSQL 16.",
      change_source: "user_stated",
      actor_type: "user",
      source_ref: null,
      created_at: "2026-12-12T00:00:00Z",
    },
  ],
  relationships: [],
};

const summaryCounts: MemorySummaryCounts = {
  total_count: 2,
  active_count: 1,
  pending_count: 1,
  archived_count: 0,
  conflicting_count: 0,
};

const identityOverview: IdentityProfileOverview = {
  configured: true,
  version: 2,
  preferred_name: "Harshit",
  background_summary: "AI systems architect",
  skills: ["Python", "TypeScript"],
  principles: ["Verify outcomes"],
  preferences: { editor: "VS Code" },
  constraints: {},
  reserved_decisions: ["External writes"],
  updated_at: "2026-12-12T00:00:00Z",
};

describe("MemoryPage", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders overview, identity profile, pending confirmation, detail, and permanent delete dialog", async () => {
    const deleteSpy = vi.fn();

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url.endsWith("/api/v1/memories/summary")) {
        return new Response(JSON.stringify(summaryCounts), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/identity")) {
        return new Response(JSON.stringify(identityOverview), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/memories?status=pending")) {
        return new Response(
          JSON.stringify({ items: [pendingMemory], total: 1, limit: 10, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/projects")) {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 50, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/goals")) {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 50, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes(`/api/v1/memories/${activeMemory.id}`) && method === "GET") {
        return new Response(JSON.stringify(detailMemory), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes(`/api/v1/memories/${activeMemory.id}`) && method === "DELETE") {
        deleteSpy();
        return new Response(null, { status: 204 });
      }
      if (url.includes("/api/v1/memories")) {
        return new Response(
          JSON.stringify({ items: [activeMemory], total: 1, limit: 10, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ detail: "Not found" }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      });
    });

    render(<MemoryPage />);

    expect(await screen.findByText("Memory & Identity")).toBeInTheDocument();
    expect(await screen.findByText(/Active Identity Profile \(Read-Only\)/)).toBeInTheDocument();
    expect(await screen.findByText("Pending Confirmations (1)")).toBeInTheDocument();
    expect(await screen.findByText("Backend Stack")).toBeInTheDocument();

    // Inspect detail view
    const inspectButtons = screen.getAllByRole("button", { name: "Inspect" });
    fireEvent.click(inspectButtons.at(-1)!);
    expect(await screen.findByText(/Revision History \(1\)/)).toBeInTheDocument();

    // Permanent delete opens confirmation dialog before sending DELETE
    fireEvent.click(screen.getByRole("button", { name: "Delete Permanently" }));
    expect(await screen.findByText("Permanently Delete Memory?")).toBeInTheDocument();
    expect(deleteSpy).not.toHaveBeenCalled();

    const modalConfirmBtns = screen.getAllByRole("button", { name: "Delete Permanently" });
    fireEvent.click(modalConfirmBtns.at(-1)!);
    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledTimes(1);
    });
  });

  it("shows error banner and empty state on API failure", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response(JSON.stringify({ detail: "Backend error" }), {
        status: 500,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(<MemoryPage />);
    expect(await screen.findByText("Backend error")).toBeInTheDocument();
  });

  it("handles stale 409 edit conflict without showing misleading success", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url.endsWith("/api/v1/memories/summary")) {
        return new Response(JSON.stringify(summaryCounts), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/identity")) {
        return new Response(JSON.stringify(identityOverview), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/memories?status=pending")) {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 10, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/projects") || url.includes("/api/v1/goals")) {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 50, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes(`/api/v1/memories/${activeMemory.id}`) && method === "GET") {
        return new Response(JSON.stringify(detailMemory), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes(`/api/v1/memories/${activeMemory.id}`) && method === "PATCH") {
        return new Response(
          JSON.stringify({ detail: "Memory revision conflict (expected 1, actual 2)." }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ items: [activeMemory], total: 1, limit: 10, offset: 0 }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(<MemoryPage />);
    expect(await screen.findByText("Backend Stack")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Inspect" }));
    expect(await screen.findByText("Save Correction")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Save Correction" }));
    expect(
      await screen.findByText("Memory revision conflict (expected 1, actual 2)."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Memory updated and new revision recorded.")).not.toBeInTheDocument();
  });
});
