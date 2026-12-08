// ====== Code Summary ======
// A done job whose fail-soft stage absorbed items shows it on its Activity row: a warning chip
// ("65/104 items failed") and, as visible text, the stage with its causes in words. A clean job shows
// neither. The helpers order causes by count and fall back to the code for an unknown category.

import { render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { itemFailuresSentences, type JobItemFailures, type JobStatus } from "../../api/jobs";
import { NavigateProvider } from "../../shell/navigation";
import { ToastProvider } from "../../shell/toast";
import { JobRow } from "./JobRow";

const FAILURES: JobItemFailures = {
  items: 104,
  failed: 65,
  stages: [
    {
      stage: "meta_chunk_loop", items: 104, failed: 65,
      by_category: { output_truncated: 20, timeout: 30, provider_busy: 15 },
    },
  ],
};

function renderWithProviders(ui: ReactElement) {
  return render(<ToastProvider><NavigateProvider navigate={vi.fn()}>{ui}</NavigateProvider></ToastProvider>);
}

function doneJob(overrides: Partial<JobStatus> = {}): JobStatus {
  return {
    job_id: "job-1", kind: "ingest", document_id: "doc-1", document_filename: "report.pdf",
    document_title: "Report", collection_id: "col-1", collection_name: "handbook", status: "done",
    cancel_requested: false, progress: 100, current_stage: null, error: null, attempt: 1,
    started_at: "2026-12-08T08:00:00Z", finished_at: "2026-12-08T09:00:00Z", updated_at: "2026-12-08T09:00:00Z",
    stalled: false, duration_seconds: 3600, total_prompt_tokens: 0, total_completion_tokens: 0, cost_usd: 0,
    items_done: null, items_total: null, failed_node_id: null, failed_node_kind: null, failed_item_index: null,
    error_type: null, item_failures: FAILURES,
    ...overrides,
  } as JobStatus;
}

describe("item failures on a job row", () => {
  it("shows the chip and the causes as visible text", () => {
    renderWithProviders(<JobRow job={doneJob()} onClick={vi.fn()} onUpdated={vi.fn()} />);

    expect(screen.getByText("65/104 items failed")).toBeTruthy();
    expect(screen.getByRole("note").textContent).toBe(
      "meta_chunk_loop: 65 of 104 items kept no value — timed out 30, answer cut at max tokens 20, provider busy or 5xx 15.",
    );
  });

  it("shows nothing for a clean job", () => {
    renderWithProviders(<JobRow job={doneJob({ item_failures: null })} onClick={vi.fn()} onUpdated={vi.fn()} />);

    expect(screen.queryByText(/items failed/)).toBeNull();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("falls back to the code of an unknown category", () => {
    const sentences = itemFailuresSentences({
      items: 2, failed: 1, stages: [{ stage: "s", items: 2, failed: 1, by_category: { brand_new_cause: 1 } }],
    });

    expect(sentences).toEqual(["s: 1 of 2 items kept no value — brand new cause 1."]);
  });
});
