import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../api/client";
import type { DomainContextResponse, DomainListResponse } from "../api/types";
import { DomainsPage } from "../pages/DomainsPage";

const SAMPLE_OVERVIEW: DomainListResponse = {
  schema_version: "1.0",
  generated_at: "2026-12-14T10:00:00Z",
  read_only: true,
  domains: [
    {
      domain: "career",
      goal_count: 1,
      measurable_goal_count: 1,
      average_completion_percentage: 50,
      milestone_count: 2,
      project_count: 1,
      task_count: 1,
      decision_count: 0,
      memory_count: 1,
      blocker_count: 0,
      commitment_count: 1,
      has_sufficient_context: true,
      missing_information_count: 0,
    },
    {
      domain: "learning",
      goal_count: 0,
      measurable_goal_count: 0,
      average_completion_percentage: null,
      milestone_count: 0,
      project_count: 0,
      task_count: 0,
      decision_count: 0,
      memory_count: 0,
      blocker_count: 0,
      commitment_count: 0,
      has_sufficient_context: false,
      missing_information_count: 2,
    },
    {
      domain: "projects",
      goal_count: 0,
      measurable_goal_count: 0,
      average_completion_percentage: null,
      milestone_count: 0,
      project_count: 0,
      task_count: 0,
      decision_count: 0,
      memory_count: 0,
      blocker_count: 0,
      commitment_count: 0,
      has_sufficient_context: false,
      missing_information_count: 2,
    },
    {
      domain: "personal",
      goal_count: 0,
      measurable_goal_count: 0,
      average_completion_percentage: null,
      milestone_count: 0,
      project_count: 0,
      task_count: 0,
      decision_count: 0,
      memory_count: 0,
      blocker_count: 0,
      commitment_count: 0,
      has_sufficient_context: false,
      missing_information_count: 2,
    },
  ],
  unclassified_counts: {
    domain: "unclassified",
    goal_count: 0,
    milestone_count: 0,
    project_count: 0,
    task_count: 2,
    decision_count: 0,
    memory_count: 1,
    has_sufficient_context: true,
  },
};

const CAREER_CTX: DomainContextResponse = {
  schema_version: "1.0",
  domain: "career",
  generated_at: "2026-12-14T10:00:00Z",
  read_only: true,
  untrusted_data_notice: "Read-only domain snapshot.",
  identity_summary: {
    configured: true,
    user_id: "u1",
    preferred_name: "Harshit",
    version: 1,
    background_summary: "",
    skills: ["Python", "PostgreSQL"],
    principles: [],
    preferences: {},
    constraints: {},
    reserved_decisions: [],
    provenance: {
      source_entity_type: "identity_profile",
      source_id: "ip1",
      provenance_type: "user_stated",
      source_trust: "high",
      confirmation_state: "confirmed",
      confidence: null,
      updated_at: null,
      eligibility_reason: "ACTIVE_IDENTITY_PROFILE",
    },
  },
  goals: [
    {
      id: "g1",
      title: "Staff Engineer Track",
      description: "",
      category: "career",
      domain: "career",
      status: "active",
      priority: "high",
      progress: 50,
      measurable: true,
      progress_state: "in_progress",
      completion_percentage: 50,
      target_date: null,
      provenance: {
        source_entity_type: "goal",
        source_id: "g1",
        provenance_type: "user_stated",
        source_trust: "high",
        confirmation_state: "confirmed",
        confidence: null,
        updated_at: null,
        eligibility_reason: "ACTIVE",
      },
    },
  ],
  goal_health: [],
  milestones: [],
  milestone_dependencies: [],
  projects: [],
  tasks: [],
  decisions: [],
  memories: [],
  outstanding_commitments: [],
  blockers: [],
  unresolved_contradictions: [],
  missing_information: [],
  deterministic_observations: [
    {
      kind: "deterministic_fact",
      provenance_type: "system_derived",
      title: "Measurable Goal Progress",
      detail: "1/1 active goals have measurable milestones.",
      confidence: null,
      supporting_entity_ids: ["g1"],
    },
  ],
  ai_recommendations: [
    {
      kind: "ai_recommendation",
      provenance_type: "ai_inferred",
      title: "AI Recommendation",
      detail: "Prioritize distributed systems design review.",
      confidence: 0.6,
      supporting_entity_ids: [],
    },
  ],
  provider_status: "succeeded",
  domain_focus: {
    domain: "career",
    target_roles: ["Staff Backend Engineer"],
    skills: ["Python", "PostgreSQL"],
    certifications_and_credentials: [],
    career_projects: [],
    identified_skill_gaps: [
      {
        kind: "ai_recommendation",
        provenance_type: "ai_inferred",
        title: "AI-Inferred Gap",
        detail: "Distributed consensus practice",
        confidence: 0.6,
        supporting_entity_ids: [],
      },
    ],
  },
  limits: {
    max_items_per_section: 10,
    max_serialized_bytes: 32768,
    serialized_bytes: 1024,
    omitted_counts: {},
    omission_reasons: [],
    truncated_for_size: false,
  },
};

const EMPTY_LEARNING_CTX: DomainContextResponse = {
  ...CAREER_CTX,
  domain: "learning",
  goals: [],
  deterministic_observations: [],
  ai_recommendations: [],
  provider_status: "not_requested",
  domain_focus: {
    domain: "learning",
    active_subjects_and_courses: [],
    assessments_and_deadlines: [],
    evidence_backed_milestones: 0,
    mastery_disclaimer: "Completion does not equal mastery.",
    identified_knowledge_gaps: [],
  },
  missing_information: [{ area: "goals", domain: "learning", reason: "No learning goals found." }],
};

describe("DomainsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders domain overview, unclassified notice, deterministic vs AI insights, and switches to empty domain", async () => {
    vi.spyOn(api, "listDomains").mockResolvedValue(SAMPLE_OVERVIEW);
    vi.spyOn(api, "getDomainContext").mockImplementation(async (dom) =>
      dom === "learning" ? EMPTY_LEARNING_CTX : CAREER_CTX,
    );

    render(<DomainsPage />);

    await waitFor(() => {
      expect(screen.getByText("Staff Engineer Track")).toBeInTheDocument();
      expect(screen.getByText("Deterministic Fact")).toBeInTheDocument();
      expect(screen.getAllByText("AI-Inferred").length).toBeGreaterThanOrEqual(2);
      expect(screen.getByText("Distributed consensus practice")).toBeInTheDocument();
      expect(screen.getByText(/Unclassified Records \(3\)/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("tab", { name: "Learning" }));

    await waitFor(() => {
      expect(screen.getByText("Completion does not equal mastery.")).toBeInTheDocument();
      expect(screen.getByText(/No goals, projects, tasks, or confirmed memories/)).toBeInTheDocument();
    });
  });

  it("displays API error state when domain loading fails", async () => {
    vi.spyOn(api, "listDomains").mockRejectedValue(new ApiError(500, "Domain service unavailable"));
    vi.spyOn(api, "getDomainContext").mockRejectedValue(
      new ApiError(500, "Domain service unavailable"),
    );

    render(<DomainsPage />);

    await waitFor(() => {
      expect(screen.getByText("Domain service unavailable")).toBeInTheDocument();
    });
  });

  it("ignores stale responses when switching domains before an earlier request resolves", async () => {
    let resolveCareer!: (val: DomainContextResponse) => void;
    const careerPromise = new Promise<DomainContextResponse>((res) => {
      resolveCareer = res;
    });

    vi.spyOn(api, "listDomains").mockResolvedValue(SAMPLE_OVERVIEW);
    vi.spyOn(api, "getDomainContext").mockImplementation((dom) =>
      dom === "career" ? careerPromise : Promise.resolve(EMPTY_LEARNING_CTX),
    );

    render(<DomainsPage />);

    // Wait for initial debounced career call, then switch to learning before career resolves
    await new Promise((r) => setTimeout(r, 200));
    fireEvent.click(screen.getByRole("tab", { name: "Learning" }));

    await waitFor(() => {
      expect(screen.getByText("Completion does not equal mastery.")).toBeInTheDocument();
    });

    // Now resolve the stale career response; learning must remain active
    resolveCareer(CAREER_CTX);
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByText("Completion does not equal mastery.")).toBeInTheDocument();
    expect(screen.queryByText("Staff Engineer Track")).not.toBeInTheDocument();
  });
});
