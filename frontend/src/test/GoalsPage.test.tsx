import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../api/client";
import type {
  Goal,
  GoalHealth,
  GoalProgress,
  GoalProposal,
  MilestoneDependencyGraph,
} from "../api/types";
import { GoalsPage } from "../pages/GoalsPage";

const SAMPLE_GOAL: Goal = {
  id: "g1",
  user_id: "u1",
  title: "Master Distributed Systems",
  description: "Learn Raft and storage internals.",
  category: "learning",
  status: "active",
  priority: "high",
  target_date: "2027-03-01",
  progress: 0,
  version: 1,
  created_at: "2026-12-14T10:00:00Z",
  updated_at: "2026-12-14T10:00:00Z",
};

const SAMPLE_PROGRESS: GoalProgress = {
  goal_id: "g1",
  measurable: false,
  progress_state: "not_yet_measurable",
  completion_percentage: null,
  evidence_completeness: null,
  dependency_readiness: null,
  total_milestones: 0,
  completed_count: 0,
  in_progress_count: 0,
  blocked_count: 0,
  pending_count: 0,
  skipped_count: 0,
  awaiting_evidence_count: 0,
  ready_for_review_count: 0,
  formula_note: "Goal has no measurable non-skipped milestones with positive weight.",
};

const SAMPLE_HEALTH: GoalHealth = {
  goal_id: "g1",
  health_state: "NEEDS_INFORMATION",
  explanation: "Goal lacks milestones.",
  underlying_facts: ["Goal has no measurable milestones."],
  affected_milestone_ids: [],
};

const SAMPLE_GRAPH: MilestoneDependencyGraph = {
  goal_id: "g1",
  milestones: [],
  edges: [],
  topological_order: [],
  has_cycle: false,
};

const SAMPLE_PROPOSAL: GoalProposal = {
  id: "p1",
  goal_id: "g1",
  goal_version_at_creation: 1,
  proposal_version: 1,
  status: "READY_FOR_REVIEW",
  model_provider: "mock",
  model_name: "paios-deterministic-mock-v1",
  proposal_json: {
    outcome_summary: "3-milestone decomposition for distributed systems.",
    milestones: [],
  },
  validation_summary_json: { milestone_count: 3 },
  missing_information_json: ["Weekly study hours not specified."],
  failure_reason: null,
  expires_at: "2026-12-17T10:00:00Z",
  approved_at: null,
  applied_at: null,
  created_at: "2026-12-14T10:05:00Z",
  updated_at: "2026-12-14T10:05:00Z",
  is_stale: false,
};

describe("GoalsPage Goal Intelligence", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("opens Goal Intelligence panel, generates a proposal, and approves it", async () => {
    vi.spyOn(api, "listGoals").mockResolvedValue({
      items: [SAMPLE_GOAL],
      total: 1,
      limit: 50,
      offset: 0,
    });
    vi.spyOn(api, "getGoalProgress").mockResolvedValue(SAMPLE_PROGRESS);
    vi.spyOn(api, "getGoalHealth").mockResolvedValue(SAMPLE_HEALTH);
    vi.spyOn(api, "getMilestoneDependencies").mockResolvedValue(SAMPLE_GRAPH);
    const listPropsSpy = vi
      .spyOn(api, "listGoalProposals")
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([SAMPLE_PROPOSAL])
      .mockResolvedValueOnce([{ ...SAMPLE_PROPOSAL, status: "APPLIED", proposal_version: 2 }]);

    const genSpy = vi.spyOn(api, "generateGoalProposal").mockResolvedValue(SAMPLE_PROPOSAL);
    const approveSpy = vi
      .spyOn(api, "approveGoalProposal")
      .mockResolvedValue({ ...SAMPLE_PROPOSAL, status: "APPLIED", proposal_version: 2 });

    render(<GoalsPage />);

    await waitFor(() => {
      expect(screen.getByText("Master Distributed Systems")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Intelligence" }));

    await waitFor(() => {
      expect(screen.getByText(/Goal Health: NEEDS_INFORMATION/)).toBeInTheDocument();
      expect(screen.getAllByText(/Not yet measurable/).length).toBeGreaterThanOrEqual(1);
      expect(screen.queryByLabelText(/Progress/i)).not.toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Generate Decomposition Proposal" }));

    await waitFor(() => {
      expect(genSpy).toHaveBeenCalledWith("g1");
      expect(screen.getByText(/3-milestone decomposition for distributed systems\./)).toBeInTheDocument();
      expect(screen.getByText(/AI-Proposed/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Approve & Apply/ }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith("g1", "p1", 1);
      expect(listPropsSpy).toHaveBeenCalledTimes(3);
    });
  });

  it("displays API error state when Goal Intelligence fails to load", async () => {
    vi.spyOn(api, "listGoals").mockResolvedValue({
      items: [SAMPLE_GOAL],
      total: 1,
      limit: 50,
      offset: 0,
    });
    vi.spyOn(api, "getGoalProgress").mockRejectedValue(new ApiError(500, "Intelligence unavailable"));
    vi.spyOn(api, "getGoalHealth").mockResolvedValue(SAMPLE_HEALTH);
    vi.spyOn(api, "getMilestoneDependencies").mockResolvedValue(SAMPLE_GRAPH);
    vi.spyOn(api, "listGoalProposals").mockResolvedValue([]);

    render(<GoalsPage />);
    await waitFor(() => {
      expect(screen.getByText("Master Distributed Systems")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Intelligence" }));

    await waitFor(() => {
      expect(screen.getByText("Intelligence unavailable")).toBeInTheDocument();
    });
  });

  it("renders authoritative completion_percentage for measurable goals without manual slider", async () => {
    vi.spyOn(api, "listGoals").mockResolvedValue({
      items: [
        {
          ...SAMPLE_GOAL,
          measurable: true,
          progress_state: "in_progress",
          completion_percentage: 62.5,
          progress: 63,
        },
      ],
      total: 1,
      limit: 50,
      offset: 0,
    });

    render(<GoalsPage />);
    await waitFor(() => {
      expect(screen.getByText("62.5%")).toBeInTheDocument();
      expect(screen.queryByLabelText(/Progress/i)).not.toBeInTheDocument();
    });
  });
});
