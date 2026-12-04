// ====== Code Summary ======
// The dry-run headline on a run a provider refused until a known instant: it names the wait (the
// quota, its model) and the local time to retry after, never the server's error text; a plain failed
// run keeps showing its error.

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { PreviewResponse } from "../../../api/preview";
import { PipelinePreviewSummary } from "./PipelinePreviewSummary";

const FAILED: PreviewResponse = {
  ok: false,
  source_filename: "demo.pdf",
  ir: null,
  chunk_count: 0,
  chunks: [],
  chunks_truncated: false,
  vector_set_count: 0,
  cost: { prompt_tokens: 0, completion_tokens: 0, cost_usd: null, priced_call_count: 0 },
  trace: [],
  warnings: [],
  failed_node_id: null,
  failed_node_kind: null,
  error: "The provider quota of a pipeline node is used up until 2026-12-04T13:30:00+00:00 — retry after it.",
};

describe("PipelinePreviewSummary — provider wait", () => {
  it("names the quota, its model and the local time to retry after", () => {
    const reset = new Date(Date.now() + 2 * 60 * 60 * 1000);
    const time = reset.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    render(
      <PipelinePreviewSummary
        result={{
          ...FAILED,
          wait: {
            reason: "provider_quota",
            resume_at: reset.toISOString(),
            stage: "enrich",
            scope: { model: "albert-large", dimension: "requests", window: "day" },
          },
        }}
      />,
    );
    const text = screen.getByText(/Retry the preview after/).textContent ?? "";
    expect(text).toContain("daily request quota for albert-large is used up");
    expect(text).toContain(time);
    expect(text).not.toContain("2026-12-04T13:30");
  });

  it("keeps the error of a run that failed without a wait", () => {
    render(<PipelinePreviewSummary result={{ ...FAILED, error: "ValueError: boom" }} />);
    expect(screen.getByText("boom")).toBeTruthy();
  });
});
