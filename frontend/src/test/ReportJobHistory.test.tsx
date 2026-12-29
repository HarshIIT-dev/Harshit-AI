import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { ReportJob } from "../api/types";
import { ReportJobHistory } from "../components/ReportJobHistory";
import { downloadReport } from "../utils/downloadReport";

vi.mock("../api/client", () => ({
  api: {
    listReportJobs: vi.fn(),
  },
}));

vi.mock("../utils/downloadReport", () => ({
  downloadReport: vi.fn(),
}));

const QUEUED_JOB: ReportJob = {
  id: "job-1",
  kind: "planning",
  source_id: "prop-1",
  status: "QUEUED",
  filename: null,
  markdown: null,
  error_message: null,
  created_at: "2026-12-29T00:00:00Z",
  completed_at: null,
};

const COMPLETED_JOB: ReportJob = {
  id: "job-2",
  kind: "execution",
  source_id: "batch-1",
  status: "COMPLETED",
  filename: "execution-report.md",
  markdown: "# Execution Report\n",
  error_message: null,
  created_at: "2026-12-29T00:01:00Z",
  completed_at: "2026-12-29T00:02:00Z",
};

const FAILED_JOB: ReportJob = {
  id: "job-3",
  kind: "planning",
  source_id: "prop-2",
  status: "FAILED",
  filename: null,
  markdown: null,
  error_message: "Report generation failed.",
  created_at: "2026-12-29T00:03:00Z",
  completed_at: "2026-12-29T00:04:00Z",
};

describe("ReportJobHistory", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it("lists jobs, filters by kind, and downloads completed reports", async () => {
    vi.mocked(api.listReportJobs)
      .mockResolvedValueOnce([COMPLETED_JOB, FAILED_JOB])
      .mockResolvedValueOnce([COMPLETED_JOB]);

    render(<ReportJobHistory />);

    await waitFor(() => expect(screen.getByText("batch-1", { exact: false })).toBeInTheDocument());
    expect(screen.getByText("Report generation failed.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Download report" }));
    expect(downloadReport).toHaveBeenCalledWith({
      filename: "execution-report.md",
      markdown: "# Execution Report\n",
      media_type: "text/markdown",
    });

    fireEvent.change(screen.getByLabelText("Filter report jobs by kind"), {
      target: { value: "execution" },
    });
    await waitFor(() =>
      expect(api.listReportJobs).toHaveBeenLastCalledWith(
        { kind: "execution", limit: 20 },
        expect.any(AbortSignal),
      ),
    );
  });

  it("polls while a job is QUEUED until it completes", async () => {
    vi.useFakeTimers();
    vi.mocked(api.listReportJobs)
      .mockResolvedValueOnce([QUEUED_JOB])
      .mockResolvedValueOnce([{ ...QUEUED_JOB, status: "COMPLETED", filename: "plan.md", markdown: "# Plan" }]);

    render(<ReportJobHistory />);

    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("QUEUED")).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(screen.getByText("COMPLETED")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download report" })).toBeInTheDocument();
  });
});
