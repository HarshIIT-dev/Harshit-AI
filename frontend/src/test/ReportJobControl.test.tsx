import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { ReportJob } from "../api/types";
import { ReportJobControl } from "../components/ReportJobControl";

vi.mock("../api/client", () => ({ api: { createReportJob: vi.fn(), getReportJob: vi.fn() } }));

const queued: ReportJob = {
  id: "job-1", kind: "execution", source_id: "batch-1", status: "QUEUED",
  filename: null, markdown: null, error_message: null, created_at: "2026-12-29T00:00:00Z",
  completed_at: null,
};

describe("ReportJobControl", () => {
  afterEach(() => vi.useRealTimers());

  it("queues and polls a report until it is ready", async () => {
    vi.useFakeTimers();
    vi.mocked(api.createReportJob).mockResolvedValue(queued);
    vi.mocked(api.getReportJob).mockResolvedValue({
      ...queued, status: "COMPLETED", filename: "report.md", markdown: "# Report",
    });
    render(<ReportJobControl kind="execution" sourceId="batch-1" />);
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Queue report" })));
    expect(api.createReportJob).toHaveBeenCalledWith("execution", "batch-1");
    expect(screen.getByRole("status")).toHaveTextContent("Report queued");
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(screen.getByRole("button", { name: "Download ready report" })).toBeInTheDocument();
  });
});
