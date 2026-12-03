// ====== Code Summary ======
// secretsToReenter: reads the keys a done import brought in blank from the counts snapshot, and
// stays empty for an import without any, a missing snapshot, or a malformed value.

import { describe, expect, it } from "vitest";
import type { TransferStatus } from "../../../api/transfers";
import { secretsToReenter } from "./secretsToReenter";

function transfer(counts: Record<string, unknown> | null): TransferStatus {
  return {
    transfer_id: "t-1",
    kind: "import",
    status: "done",
    progress: 100,
    stage: null,
    counts,
    error: null,
    collection_id: "c-1",
    collection_name: "Imported",
    size_bytes: null,
    format_version: null,
    dense_dim: null,
    expires_at: null,
    started_at: null,
    finished_at: null,
    created_at: "2026-12-03T12:00:00Z",
    updated_at: "2026-12-03T12:00:00Z",
  };
}

describe("secretsToReenter", () => {
  it("lists the keys the import brought in blank", () => {
    const counts = { documents: 2, secrets_to_reenter: ["pipeline.ctx.api_key", "search.rerank.api_key"] };
    expect(secretsToReenter(transfer(counts))).toEqual(["pipeline.ctx.api_key", "search.rerank.api_key"]);
  });

  it("is empty when there are none, no counts, or a malformed value", () => {
    expect(secretsToReenter(transfer({ documents: 2 }))).toEqual([]);
    expect(secretsToReenter(transfer(null))).toEqual([]);
    expect(secretsToReenter(transfer({ secrets_to_reenter: "pipeline.ctx.api_key" }))).toEqual([]);
    expect(secretsToReenter(transfer({ secrets_to_reenter: [3, "pipeline.ctx.api_key"] }))).toEqual([
      "pipeline.ctx.api_key",
    ]);
  });
});
