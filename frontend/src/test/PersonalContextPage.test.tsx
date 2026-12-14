import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../api/client";
import type { PersonalContextSnapshot } from "../api/types";
import { PersonalContextPage } from "../pages/PersonalContextPage";

function makeSnapshot(overrides: Partial<PersonalContextSnapshot> = {}): PersonalContextSnapshot {
  return {
    schema_version: "1.0",
    generated_at: "2026-12-14T12:00:00Z",
    read_only: true,
    untrusted_memory_notice: "Untrusted snapshot notice.",
    requested_scope: "unified",
    selected_domains: ["career", "learning", "projects", "personal"],
    identity: {
      configured: true,
      user_id: "u1",
      preferred_name: "Harshit",
      version: 2,
      background_summary: "AI Systems Engineer",
      skills: ["Python", "PostgreSQL"],
      principles: ["Verify before claiming done"],
      preferences: {},
      constraints: {},
      reserved_decisions: [],
      provenance: {
        source_entity_type: "identity_profile",
        source_id: "id1",
        provenance_type: "user_stated",
        source_trust: "high",
        confirmation_state: "confirmed",
        confidence: null,
        updated_at: "2026-12-14T11:00:00Z",
        eligibility_reason: "ACTIVE_IDENTITY_PROFILE",
      },
    },
    domain_summaries: [],
    active_goals: [
      {
        id: "g1",
        title: "Staff AI Engineer Portfolio",
        description: "Build reliable systems",
        category: "career",
        domain: "career",
        status: "active",
        priority: "high",
        progress: 60,
        target_date: null,
        provenance: {
          source_entity_type: "goal",
          source_id: "g1",
          provenance_type: "user_stated",
          source_trust: "high",
          confirmation_state: "confirmed",
          confidence: null,
          updated_at: "2026-12-14T11:00:00Z",
          eligibility_reason: "ACTIVE_OR_PAUSED_GOAL",
        },
      },
    ],
    relevant_milestones: [],
    associated_projects: [
      {
        id: "p1",
        name: "PAIOS Core",
        description: "Personal AI OS",
        goal_id: "g1",
        domain: "career",
        status: "active",
        priority: "high",
        start_date: null,
        target_date: null,
        architecture_summary: "FastAPI + PostgreSQL 16 + React",
        technology_stack: ["FastAPI", "PostgreSQL"],
        current_blockers: [],
        next_actions: [],
        provenance: {
          source_entity_type: "project",
          source_id: "p1",
          provenance_type: "user_stated",
          source_trust: "high",
          confirmation_state: "confirmed",
          confidence: null,
          updated_at: "2026-12-14T11:00:00Z",
          eligibility_reason: "ACTIVE_OR_PAUSED_PROJECT",
        },
      },
    ],
    relevant_decisions: [],
    relevant_tasks: [
      {
        id: "t1",
        title: "Audit Phase 6A boundaries",
        description: "",
        status: "pending",
        priority: "high",
        project_id: "p1",
        goal_id: "g1",
        domain: "career",
        due_date: null,
        completed_at: null,
        provenance: {
          source_entity_type: "task",
          source_id: "t1",
          provenance_type: "user_stated",
          source_trust: "high",
          confirmation_state: "confirmed",
          confidence: null,
          updated_at: "2026-12-14T11:00:00Z",
          eligibility_reason: "OPEN_OPERATIONAL_TASK",
        },
      },
    ],
    relevant_memories: [
      {
        id: "m1",
        category: "semantic",
        title: "Preferred Stack",
        content: "Uses Python 3.12 and strict TypeScript.",
        domain: "career",
        project_id: "p1",
        goal_id: "g1",
        has_conflict: true,
        conflicting_memory_ids: ["m2"],
        retrieval_score: 0.91,
        provenance: {
          source_entity_type: "memory_item",
          source_id: "m1",
          provenance_type: "user_stated",
          source_trust: "high",
          confirmation_state: "confirmed",
          confidence: 1.0,
          updated_at: "2026-12-14T11:00:00Z",
          eligibility_reason: "CONFIRMED_ACTIVE_UNEXPIRED",
        },
      },
    ],
    missing_information: [
      {
        area: "learning",
        domain: "learning",
        reason: "No learning goals configured yet.",
      },
    ],
    unresolved_contradictions: [
      {
        memory_id: "m1",
        conflicting_memory_id: "m2",
        memory_title: "Preferred Stack",
        conflicting_memory_title: "Legacy Stack",
        relation_type: "contradicts",
        resolution_status: "unresolved",
      },
    ],
    limits: {
      max_items_per_section: 10,
      max_serialized_bytes: 32768,
      serialized_bytes: 2048,
      omitted_counts: { relevant_memories: 2 },
      omission_reasons: ["MAX_ITEMS_PER_SECTION"],
      truncated_for_size: false,
    },
    ...overrides,
  };
}

describe("PersonalContextPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders identity, goals, projects, tasks, memories, provenance, contradictions, missing info, and switches domains", async () => {
    const spy = vi
      .spyOn(api, "getPersonalContext")
      .mockResolvedValueOnce(makeSnapshot())
      .mockResolvedValueOnce(
        makeSnapshot({
          requested_scope: "learning",
          selected_domains: ["learning"],
          active_goals: [],
          associated_projects: [],
          relevant_tasks: [],
          relevant_memories: [],
          unresolved_contradictions: [],
          limits: {
            max_items_per_section: 10,
            max_serialized_bytes: 32768,
            serialized_bytes: 512,
            omitted_counts: {},
            omission_reasons: [],
            truncated_for_size: false,
          },
        }),
      );

    render(<PersonalContextPage />);

    expect(screen.getByText(/Assembling personal context snapshot/i)).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText(/Harshit/)).toBeInTheDocument();
    });

    expect(screen.getByText(/Staff AI Engineer Portfolio/)).toBeInTheDocument();
    expect(screen.getByText(/PAIOS Core/)).toBeInTheDocument();
    expect(screen.getByText(/Audit Phase 6A boundaries/)).toBeInTheDocument();
    expect(screen.getByText(/Uses Python 3.12 and strict TypeScript\./)).toBeInTheDocument();
    expect(screen.getByText(/Unresolved Contradictions/)).toBeInTheDocument();
    expect(screen.getByText(/Missing Information/)).toBeInTheDocument();
    expect(screen.getByText(/Context Limits Applied:/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Learning" }));

    await waitFor(() => {
      expect(spy).toHaveBeenLastCalledWith({ scope: "learning", q: undefined });
      expect(screen.getByText(/No active goals in this scope\./)).toBeInTheDocument();
    });
  });

  it("renders API error state including unauthorized errors cleanly", async () => {
    vi.spyOn(api, "getPersonalContext").mockRejectedValueOnce(
      new ApiError(401, "Not authenticated"),
    );

    render(<PersonalContextPage />);

    await waitFor(() => {
      expect(screen.getByText(/Not authenticated/)).toBeInTheDocument();
    });
  });
});
