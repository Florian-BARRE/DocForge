// ====== Code Summary ======
// Render smoke-test for the fleet's tag filter: `availableTags` is derived from the loaded
// collections (never hardcoded), and selecting one narrows `visibleEntries` to collections
// carrying it (OR semantics against the selection) without dropping the others' data; and, while the
// live probes are pending, the health filter/sort read the probe the server recorded for each row.

import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CollectionListItem } from "../../../api/collections";
import { useCollectionsFleet } from "./useCollectionsFleet";

vi.mock("../../../api/collections", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/collections")>()),
  listCollections: vi.fn(),
  getCollectionHealth: vi.fn(() => new Promise(() => {})), // never resolves — health isn't under test
}));

vi.mock("../../../api/corpus", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/corpus")>()),
  queryDocuments: vi.fn(() => new Promise(() => {})),
}));

vi.mock("../../../api/jobs", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/jobs")>()),
  getQueueDepth: vi.fn(() => new Promise(() => {})),
}));

const { listCollections } = await import("../../../api/collections");

function collectionFixture(id: string, name: string, tags: string[]): CollectionListItem {
  return {
    id, name, tags,
    supported_formats: ["pdf"],
    max_file_size_bytes: 10_000_000,
    job_timeout_seconds: null,
    needs_reindex: false,
    created_at: "2026-01-01T00:00:00Z",
    pipeline: {},
    search: {},
    fields: [],
    estimate_overrides: null,
    trace_verbosity: "shape", title_field: null,
    health: { verdict: "empty", probe: null, doc_count: 0, chunk_count: 0, last_ingest_at: null },
  };
}

describe("useCollectionsFleet — tag filter", () => {
  it("derives availableTags from the fleet and narrows visibleEntries on selection (OR semantics)", async () => {
    vi.mocked(listCollections).mockResolvedValue([
      collectionFixture("a", "Finance Reports", ["finance", "q3"]),
      collectionFixture("b", "Legal Contracts", ["legal"]),
      collectionFixture("c", "Untagged Docs", []),
    ]);

    const { result } = renderHook(() => useCollectionsFleet());

    await waitFor(() => expect(result.current.collections).not.toBeNull());
    expect(result.current.availableTags).toEqual(["finance", "legal", "q3"]);
    expect(result.current.visibleEntries).toHaveLength(3);

    act(() => result.current.setSelectedTags(["finance"]));
    expect(result.current.visibleEntries.map((e) => e.collection.id)).toEqual(["a"]);

    // OR semantics: adding a second tag ADDS matches rather than narrowing further.
    act(() => result.current.setSelectedTags(["finance", "legal"]));
    expect(result.current.visibleEntries.map((e) => e.collection.id).sort()).toEqual(["a", "b"]);
  });

  it("matches the name search box against tags too", async () => {
    vi.mocked(listCollections).mockResolvedValue([
      collectionFixture("a", "Finance Reports", ["finance", "q3"]),
      collectionFixture("b", "Legal Contracts", ["legal"]),
    ]);

    const { result } = renderHook(() => useCollectionsFleet());
    await waitFor(() => expect(result.current.collections).not.toBeNull());

    act(() => result.current.setSearchQuery("legal"));
    expect(result.current.visibleEntries.map((e) => e.collection.id)).toEqual(["b"]);
  });
});

describe("useCollectionsFleet — recorded health while the live probe is pending", () => {
  it("filters and sorts by the recorded probe until the live one answers", async () => {
    const down = collectionFixture("a", "Product manuals", []);
    down.health = { ...down.health, probe: { outcome: "down", checked_at: "2026-12-03T09:00:00Z" } };
    const unchecked = collectionFixture("b", "Research papers", []);
    vi.mocked(listCollections).mockResolvedValue([unchecked, down]);

    const { result } = renderHook(() => useCollectionsFleet());
    await waitFor(() => expect(result.current.collections).not.toBeNull());

    // The live probes never answer here: the recorded "down" alone puts the card under attention.
    act(() => result.current.setHealthFilter("attention"));
    expect(result.current.visibleEntries.map((e) => e.collection.id)).toEqual(["a"]);

    // Worst first: the recorded "down" sorts ahead of the never-probed collection.
    act(() => result.current.setHealthFilter("all"));
    act(() => result.current.setSortKey("health"));
    expect(result.current.visibleEntries.map((e) => e.collection.id)).toEqual(["a", "b"]);
  });
});
