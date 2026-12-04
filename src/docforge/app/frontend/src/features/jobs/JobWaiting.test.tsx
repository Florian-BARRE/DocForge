// ====== Code Summary ======
// A waiting (parked) job on the jobs screens: its row offers Cancel (no worker holds it, so the
// server cancels it at once — never the running job's Stop/Force), shows its reason under the bar,
// the status tabs offer a Waiting filter, and the detail model shows no ETA nor "running long" while
// the job waits (no stage is open).

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import type { JobEvent, JobStatus } from "../../api/jobs";
import { NavigateProvider } from "../../shell/navigation";
import { ToastProvider } from "../../shell/toast";
import { JobRow } from "./JobRow";
import { JobStatusTabs, TAB_STATUS } from "./JobStatusTabs";
import { deriveJobProgress } from "./state/jobDetailModel";

vi.mock("../../api/jobs", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/jobs")>()),
  cancelJob: vi.fn(),
}));

const { cancelJob } = await import("../../api/jobs");

function renderWithProviders(ui: ReactElement) {
  return render(<ToastProvider><NavigateProvider navigate={vi.fn()}>{ui}</NavigateProvider></ToastProvider>);
}

function waitingJob(overrides: Partial<JobStatus> = {}): JobStatus {
  return {
    job_id: "job-1", kind: "ingest", document_id: "doc-1", document_filename: "annual-report.pdf",
    document_title: "Annual report", collection_id: "col-1", collection_name: "handbook", status: "waiting",
    cancel_requested: false, progress: 55, current_stage: "enrich", error: null, attempt: 1,
    started_at: "2026-12-04T08:00:00Z", finished_at: null, updated_at: "2026-12-04T09:00:00Z", stalled: false,
    duration_seconds: 3600, total_prompt_tokens: 0, total_completion_tokens: 0, cost_usd: 0, items_done: null,
    items_total: null, failed_node_id: null, failed_node_kind: null, failed_item_index: null, error_type: null,
    wait: {
      reason: "provider_quota", resume_at: new Date(Date.now() + 3 * 3600_000).toISOString(), count: 1,
      stage: "enrich", scope: { model: "openweight-medium", dimension: "tokens", window: "day" },
    },
    ...overrides,
  };
}

describe("a waiting job's row", () => {
  it("offers Cancel only, and cancels it at once after the confirm", async () => {
    vi.mocked(cancelJob).mockResolvedValue({
      job_id: "job-1", status: "cancelled", cancel_requested: false, outcome: "cancelled", detail: "cancelled",
    });
    const onUpdated = vi.fn();
    renderWithProviders(<JobRow job={waitingJob()} onClick={vi.fn()} onUpdated={onUpdated} />);

    expect(screen.queryByText("Stop")).toBeNull();
    expect(screen.queryByText("Force")).toBeNull();
    fireEvent.click(screen.getByText("Cancel"));
    expect(screen.getByText("Cancel this waiting job?")).toBeTruthy();
    fireEvent.click(screen.getByText("Confirm"));

    await waitFor(() => expect(onUpdated).toHaveBeenCalledWith({ status: "cancelled", cancel_requested: false }));
    expect(cancelJob).toHaveBeenCalledWith("job-1", false);
  });

  it("shows the resume time on its chip and the reason under the bar", () => {
    renderWithProviders(<JobRow job={waitingJob()} onClick={vi.fn()} onUpdated={vi.fn()} />);
    expect(screen.getByText(/^waiting until /)).toBeTruthy();
    expect(screen.getByText(/daily token quota for openweight-medium is used up/)).toBeTruthy();
  });
});

describe("the waiting state on the jobs screens", () => {
  it("has its own status tab", () => {
    expect(TAB_STATUS.waiting).toEqual(["waiting"]);
  });

  it("wraps the status strip so Done and Failed stay visible on a phone", () => {
    render(<JobStatusTabs active="all" onSelect={vi.fn()} />);
    const strip = screen.getByRole("group", { name: "Filter jobs by status" });
    expect(strip.style.flexWrap).toBe("wrap");
    expect(strip.style.overflowX).toBe("");
    expect(screen.getByText("Failed")).toBeTruthy();
  });

  it("shows no ETA nor running-long while the job waits", () => {
    const open: JobEvent = {
      stage: "enrich", status: "waiting", node_kind: "action", started_at: "2026-12-04T08:00:00Z",
      finished_at: null, detail: null, prompt_tokens: null, completion_tokens: null, cost_usd: null, score: null,
      node_path: "enrich", depth: 0, parent_path: null, item_index: null,
    } as JobEvent;
    const progress = deriveJobProgress(waitingJob(), [open], { enrich: 10, embed: 20 }, Date.parse("2026-12-04T12:00:00Z"));
    expect(progress.running).toBe(true);
    expect(progress.etaSeconds).toBe(0);
    expect(progress.runningLong).toBe(false);
    expect(progress.elapsedInStageSeconds).toBeNull();
  });
});
