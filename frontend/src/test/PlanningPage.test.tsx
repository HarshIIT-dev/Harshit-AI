import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PlanningPage } from "../pages/PlanningPage";
import { api } from "../api/client";
import type { PlanningCapacityState, PlanningProposal } from "../api/types";

vi.mock("../api/client", () => ({
  api: {
    getPlanningCapacity: vi.fn(),
    getPlanningReport: vi.fn(),
    updatePlanningCapacity: vi.fn(),
    listPlanningProposals: vi.fn(),
    generatePlanningProposal: vi.fn(),
    refreshPlanningProposal: vi.fn(),
    adjustPlanningProposal: vi.fn(),
    approvePlanningProposal: vi.fn(),
    rejectPlanningProposal: vi.fn(),
    listReportJobs: vi.fn(),
  },
}));

const CAP_CONFIGURED: PlanningCapacityState = {
  capacity_configured: true,
  timezone: "UTC",
  weekday_capacity_hours: 6,
  weekend_capacity_hours: null,
  weekly_capacity_hours: null,
  buffer_ratio: 0.15,
  max_domain_share_ratio: 0.6,
  existing_commitments_hours_per_day: {},
  day_off_dates: [],
  version: 1,
};

const PROPOSAL_READY: PlanningProposal = {
  id: "prop-1",
  user_id: "user-1",
  horizon: "daily",
  scope_domain: null,
  scope_goal_id: null,
  start_date: "2026-12-15",
  end_date: "2026-12-15",
  status: "READY_FOR_REVIEW",
  plan_version: 1,
  supersedes_plan_id: null,
  source_state_hash: "abcdef1234567890",
  scoring_model_version: "6d.1.v1",
  is_stale: false,
  is_expired: false,
  freshness_reason: null,
  capacity_snapshot: {},
  capacity_summary: {
    capacity_configured: true,
    total_net_available_hours: 5.1,
    total_scheduled_hours: 2.0,
    total_remaining_hours: 3.1,
    overcommitted: false,
    overcommitment_hours: 0,
    daily_windows: [],
  },
  cross_domain_summary: {},
  missing_information: [],
  metadata: {},
  approval_note: null,
  rejection_reason: null,
  stale_reason: null,
  expires_at: "2026-12-16T12:00:00Z",
  approved_at: null,
  rejected_at: null,
  stale_at: null,
  superseded_at: null,
  created_at: "2026-12-15T10:00:00Z",
  updated_at: "2026-12-15T10:00:00Z",
  items: [
    {
      id: "item-1",
      task_id: "task-1",
      task_title: "Prepare System Design",
      milestone_id: null,
      goal_id: "goal-1",
      domain: "career",
      scheduled_date: "2026-12-15",
      bucket: "must_do",
      rank_position: 1,
      priority_score: 88.5,
      estimated_hours: 2.0,
      is_user_pinned: false,
      score_breakdown: {},
      explanation: {
        deadline_and_dependency_note: "Hard deadline 2026-12-15 (+0d); Dependencies clear.",
      },
      blocker_reasons: [],
    },
  ],
};

describe("PlanningPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listReportJobs).mockResolvedValue([]);
  });

  it("downloads the selected proposal report", async () => {
    vi.mocked(api.getPlanningCapacity).mockResolvedValue(CAP_CONFIGURED);
    vi.mocked(api.listPlanningProposals).mockResolvedValue({ items: [PROPOSAL_READY], total: 1 });
    vi.mocked(api.getPlanningReport).mockResolvedValue({
      proposal_id: "prop-1", filename: "planning.md", media_type: "text/markdown", markdown: "# Report\n",
    });
    const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:report");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      render(<PlanningPage />);
      fireEvent.click(await screen.findByRole("button", { name: "Download report" }));
      await waitFor(() => expect(click).toHaveBeenCalled());
      expect(api.getPlanningReport).toHaveBeenCalledWith("prop-1");
      expect(create).toHaveBeenCalledWith(expect.any(Blob));
    } finally {
      click.mockRestore();
      create.mockRestore();
      revoke.mockRestore();
    }
  });

  it("renders proposal, opens plan-only approval dialog, and approves cleanly", async () => {
    vi.mocked(api.getPlanningCapacity).mockResolvedValue(CAP_CONFIGURED);
    vi.mocked(api.listPlanningProposals).mockResolvedValue({
      items: [PROPOSAL_READY],
      total: 1,
    });
    vi.mocked(api.approvePlanningProposal).mockResolvedValue({
      ...PROPOSAL_READY,
      status: "APPROVED",
      approved_at: "2026-12-15T11:00:00Z",
    });

    render(<PlanningPage />);

    expect(await screen.findByText(/Prepare System Design/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Approve Plan" }));

    expect(
      await screen.findByText(/No tasks will be executed automatically/i),
    ).toBeInTheDocument();
    const confirmButtons = screen.getAllByRole("button", { name: "Approve Plan" });
    const confirmBtn = confirmButtons[confirmButtons.length - 1];
    expect(confirmBtn).toBeDefined();
    fireEvent.click(confirmBtn!);

    await waitFor(() => {
      expect(api.approvePlanningProposal).toHaveBeenCalledWith("prop-1", {
        expected_version: 1,
      });
    });
    expect(await screen.findByText(/Historical Approved Plan \(Immutable\)/i)).toBeInTheDocument();
  });

  it("shows stale warning when proposal source state changed", async () => {
    vi.mocked(api.getPlanningCapacity).mockResolvedValue({
      ...CAP_CONFIGURED,
      capacity_configured: false,
      weekday_capacity_hours: null,
    });
    vi.mocked(api.listPlanningProposals).mockResolvedValue({
      items: [
        {
          ...PROPOSAL_READY,
          status: "STALE",
          is_stale: true,
          freshness_reason: "Task effort changed.",
        },
      ],
      total: 1,
    });

    render(<PlanningPage />);
    expect(await screen.findByText(/Proposal is STALE/i)).toBeInTheDocument();
    expect(screen.getByText(/Working capacity is not configured/i)).toBeInTheDocument();
  });
});
