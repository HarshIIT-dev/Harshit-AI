import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { UserProfile } from "../api/types";
import { SettingsPage } from "../pages/SettingsPage";
import { downloadReport } from "../utils/downloadReport";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getProviderStatus: vi.fn(),
      getSystemUsage: vi.fn(),
      getExecutionPause: vi.fn(),
      setExecutionPause: vi.fn(),
      getToolControls: vi.fn(),
      setToolControl: vi.fn(),
      getBudgets: vi.fn(),
      updateBudgets: vi.fn(),
      testProviderConnection: vi.fn(),
      exportOwnerData: vi.fn(),
      updateProfile: vi.fn(),
    },
  };
});

vi.mock("../utils/downloadReport", () => ({
  downloadReport: vi.fn(),
}));

const USER: UserProfile = {
  id: "u-1",
  email: "owner@example.com",
  display_name: "Owner",
  role: "owner",
  status: "active",
  identity_principles: ["Be thorough"],
  preferences: {},
  created_at: "2026-12-29T00:00:00Z",
  updated_at: "2026-12-29T00:00:00Z",
};

describe("SettingsPage", () => {
  it("renders provider status and owner-scoped usage observability", async () => {
    vi.mocked(api.getProviderStatus).mockResolvedValue({
      provider: "mock",
      model: "paios-deterministic-mock-v1",
      configured: true,
      last_test_ok: null,
      last_test_message: null,
      last_tested_at: null,
    });
    vi.mocked(api.getSystemUsage).mockResolvedValue({
      total_agent_runs: 4,
      completed_agent_runs: 3,
      failed_agent_runs: 1,
      total_prompt_tokens: 500,
      total_completion_tokens: 250,
      total_tokens: 750,
      avg_latency_ms: 120.5,
      runs_by_provider: { mock: 4 },
      execution_batches_total: 2,
      execution_batches_succeeded: 1,
      report_jobs_queued: 1,
      report_jobs_completed: 2,
      report_jobs_failed: 0,
    });
    vi.mocked(api.getExecutionPause).mockResolvedValue({
      paused: false,
      reason: null,
      updated_at: null,
    });
    vi.mocked(api.setExecutionPause).mockResolvedValue({
      paused: true,
      reason: "Owner manual safety pause.",
      updated_at: "2026-12-29T00:00:00Z",
    });
    vi.mocked(api.getToolControls).mockResolvedValue([
      { tool_name: "research.mock_search", enabled: true },
    ]);
    vi.mocked(api.setToolControl).mockResolvedValue([
      { tool_name: "research.mock_search", enabled: false },
    ]);
    vi.mocked(api.getBudgets).mockResolvedValue({
      max_batch_items: 50,
      max_chunk_items: 10,
      daily_token_budget: null,
    });
    vi.mocked(api.updateBudgets).mockResolvedValue({
      max_batch_items: 10,
      max_chunk_items: 5,
      daily_token_budget: 2000,
    });

    render(
      <SettingsPage
        user={USER}
        theme="dark"
        onToggleTheme={vi.fn()}
        onUserUpdated={vi.fn()}
      />,
    );

    await waitFor(() => expect(screen.getByText("Usage & Observability")).toBeInTheDocument());
    expect(screen.getByText("750")).toBeInTheDocument();
    expect(screen.getByText("120.5 ms")).toBeInTheDocument();
    expect(screen.getByText(/1 queued \/ 2 completed \/ 0 failed/)).toBeInTheDocument();

    vi.mocked(api.exportOwnerData).mockResolvedValue({ schema_version: "1.0", goals: [] });
    fireEvent.click(screen.getByRole("button", { name: "Export My Data (JSON)" }));
    await waitFor(() => expect(api.exportOwnerData).toHaveBeenCalledTimes(1));
    expect(downloadReport).toHaveBeenCalledWith(
      expect.objectContaining({ media_type: "application/json" }),
    );

    await waitFor(() => expect(screen.getByText("ACTIVE")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Pause Execution" }));
    await waitFor(() => expect(screen.getByText("PAUSED")).toBeInTheDocument());
    expect(api.setExecutionPause).toHaveBeenCalledWith(true, "Owner manual safety pause.");

    fireEvent.click(screen.getByRole("button", { name: "Disable research.mock_search" }));
    await waitFor(() =>
      expect(api.setToolControl).toHaveBeenCalledWith("research.mock_search", false),
    );

    await waitFor(() => expect(screen.getByLabelText("Max Batch Items")).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("Max Batch Items"), { target: { value: "10" } });
    fireEvent.change(screen.getByLabelText("Max Chunk Items"), { target: { value: "5" } });
    fireEvent.change(screen.getByLabelText("Daily Token Budget"), { target: { value: "2000" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Budgets" }));
    await waitFor(() =>
      expect(api.updateBudgets).toHaveBeenCalledWith({
        max_batch_items: 10,
        max_chunk_items: 5,
        daily_token_budget: 2000,
      }),
    );
  });
});
