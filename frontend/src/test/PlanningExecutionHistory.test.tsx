import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { PlanningExecutionHistory } from "../components/PlanningExecutionHistory";

vi.mock("../api/client", () => ({ api: { listPlanningExecutions: vi.fn() } }));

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
});
