import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { ResolveExecutionDialog } from "../components/ResolveExecutionDialog";

vi.mock("../api/client", () => ({ api: { resolveUncertainPlanningExecution: vi.fn() } }));

describe("ResolveExecutionDialog", () => {
  it("submits an evidence object and closes after success", async () => {
    const onResolved = vi.fn();
    vi.mocked(api.resolveUncertainPlanningExecution).mockResolvedValue({} as never);
    render(<ResolveExecutionDialog batchId="batch" itemId="item" onClose={vi.fn()} onResolved={onResolved} />);
    fireEvent.change(screen.getByLabelText("Evidence type"), { target: { value: "inspection" } });
    fireEvent.change(screen.getByLabelText("Proof reference"), { target: { value: "reference" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit resolution" }));
    await waitFor(() => expect(onResolved).toHaveBeenCalled());
    expect(api.resolveUncertainPlanningExecution).toHaveBeenCalledWith("batch", "item", {
      resolution_outcome: "STILL_UNKNOWN", evidence_type: "inspection", proof_ref: "reference", evidence_json: {},
    });
  });

  it("reports malformed evidence without submitting", async () => {
    vi.mocked(api.resolveUncertainPlanningExecution).mockClear();
    render(<ResolveExecutionDialog batchId="batch" itemId="item" onClose={vi.fn()} onResolved={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("Evidence type"), { target: { value: "inspection" } });
    fireEvent.change(screen.getByLabelText("Proof reference"), { target: { value: "reference" } });
    fireEvent.change(screen.getByLabelText("Evidence JSON"), { target: { value: "[]" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit resolution" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Evidence must be a JSON object.");
    expect(api.resolveUncertainPlanningExecution).not.toHaveBeenCalled();
  });
});
