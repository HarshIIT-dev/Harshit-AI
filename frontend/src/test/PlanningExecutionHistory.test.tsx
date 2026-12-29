import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { PlanningExecutionHistory } from "../components/PlanningExecutionHistory";

vi.mock("../api/client", () => ({ api: {
  listPlanningExecutions: vi.fn(),
  getExecutionReport: vi.fn(),
  preparePlanningExecution: vi.fn(),
  runPlanningExecution: vi.fn(),
  cancelPlanningExecution: vi.fn(),
  retryPlanningExecution: vi.fn(),
  decidePlanningExecutionApproval: vi.fn(),
} }));

describe("PlanningExecutionHistory", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows the empty history and can refresh", async () => {
    vi.mocked(api.listPlanningExecutions).mockResolvedValue([]);
    render(<PlanningExecutionHistory proposalId="plan-1" />);
    expect(await screen.findByText("No execution batches yet.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(api.listPlanningExecutions).toHaveBeenCalledTimes(2);
  });

  it("shows a load error", async () => {
    vi.mocked(api.listPlanningExecutions).mockRejectedValue(new Error("Unavailable"));
    render(<PlanningExecutionHistory proposalId="plan-1" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Unavailable");
  });

  it("asks for confirmation before preparing an execution batch", async () => {
    vi.mocked(api.listPlanningExecutions).mockResolvedValue([]);
    vi.mocked(api.preparePlanningExecution).mockResolvedValue({} as never);
    render(<PlanningExecutionHistory proposalId="plan-1" />);
    await screen.findByText("No execution batches yet.");
    fireEvent.click(screen.getByRole("button", { name: "Prepare execution" }));
    expect(api.preparePlanningExecution).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(api.preparePlanningExecution).toHaveBeenCalledWith("plan-1", expect.any(String));
    await screen.findByText("No execution batches yet.");
  });

  it("downloads a report for the selected batch", async () => {
    vi.mocked(api.listPlanningExecutions).mockResolvedValue([{
      id: "batch-1", planning_plan_id: "plan-1", planning_plan_version: 1,
      retry_of_batch_id: null, status: "SUCCEEDED", total_items: 0, eligible_items: 0,
      blocked_items: 0, failure_reason: null, created_at: "2026-12-29T00:00:00Z",
      updated_at: "2026-12-29T00:00:00Z", items: [],
    }]);
    vi.mocked(api.getExecutionReport).mockResolvedValue({
      batch_id: "batch-1", filename: "execution.md", media_type: "text/markdown", markdown: "# Report",
    });
    const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:report");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      render(<PlanningExecutionHistory proposalId="plan-1" />);
      const summary = await screen.findByText(/SUCCEEDED/);
      fireEvent.click(summary);
      fireEvent.click(screen.getByRole("button", { name: "Download execution report" }));
      await vi.waitFor(() => expect(click).toHaveBeenCalled());
      expect(api.getExecutionReport).toHaveBeenCalledWith("batch-1");
      expect(create).toHaveBeenCalledWith(expect.any(Blob));
    } finally {
      click.mockRestore();
      create.mockRestore();
      revoke.mockRestore();
    }
  });
});
