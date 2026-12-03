// ====== Code Summary ======
// fleetVerdict — the fleet card shows the last RECORDED probe with its age until the live probe
// answers, never "ready" without a probe ("Not checked"), the live probe once it answers, and an
// honest "Health unknown" when nothing was ever recorded and the live check failed.
// recordedHealthVerdict — the same recorded state, in the live vocabulary, for the filter and sort.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CollectionHealth, CollectionHealthSummary, RecordedProbe } from "../../api/collections";
import { fleetVerdict, recordedHealthVerdict } from "./fleetVerdict";

const NOW = new Date("2026-12-03T12:00:00Z");

function summary(overrides: Partial<CollectionHealthSummary> = {}): CollectionHealthSummary {
  return { verdict: "empty", probe: null, doc_count: 0, chunk_count: 0, last_ingest_at: null, ...overrides };
}

function probe(outcome: RecordedProbe["outcome"], checked_at: string): RecordedProbe {
  return { outcome, checked_at };
}

const liveOperational: CollectionHealth = {
  collection_id: "c1", verdict: "operational", reason: "Operational — 42 vectors indexed and all providers reachable.",
  checked_at: "2026-12-03T11:59:50Z",
  ingest: { buildable: true, build_error: null, providers: [] },
  search: { buildable: true, search_operational: true, build_error: null, providers: [], index: { vector_count: 42, last_ingest_at: null } },
};

describe("fleetVerdict", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
  });
  afterEach(() => vi.useRealTimers());

  it("never calls an unprobed collection ready while the live check runs", () => {
    const verdict = fleetVerdict(summary({ verdict: "empty", probe: null }), null, null);
    expect(verdict.label).toBe("Not checked");
    expect(verdict.tone).toBe("dim");
    expect(verdict.checkedLabel).toBe("checking…");
  });

  it("shows the recorded probe with its age before the live one answers", () => {
    const verdict = fleetVerdict(summary({ probe: probe("down", "2026-12-03T09:00:00Z") }), null, null);
    expect(verdict).toMatchObject({ label: "Down", tone: "error", checkedLabel: "checked 3h ago" });
    expect(verdict.detail).toContain("Checking live");
  });

  it("reads empty / operational only after a probe found every provider reachable", () => {
    const at = "2026-12-03T11:00:00Z";
    expect(fleetVerdict(summary({ probe: probe("reachable", at) }), null, null).label).toBe("Empty");
    expect(fleetVerdict(summary({ verdict: "operational", probe: probe("reachable", at) }), null, null).label).toBe("Operational");
  });

  it("keeps the recorded probe when the live check fails, and says the live check failed", () => {
    const verdict = fleetVerdict(summary({ probe: probe("degraded", "2026-12-02T12:00:00Z") }), null, "HTTP 502");
    expect(verdict).toMatchObject({ label: "Degraded", tone: "warn", checkedLabel: "checked 1d ago" });
    expect(verdict.detail).toContain("Live check failed — HTTP 502.");
  });

  it("says health is unknown when nothing was ever recorded and the live check failed", () => {
    const verdict = fleetVerdict(summary(), null, "HTTP 502");
    expect(verdict).toMatchObject({ label: "Health unknown", tone: "warn", checkedLabel: "never checked" });
  });

  it("switches to the live probe once it answers", () => {
    const verdict = fleetVerdict(summary({ probe: probe("down", "2026-12-01T12:00:00Z") }), liveOperational, null);
    expect(verdict).toMatchObject({ label: "Operational", tone: "ok", checkedLabel: "checked just now" });
    expect(verdict.detail).toBe(liveOperational.reason);
  });

  it("puts a structurally broken pipeline first, whatever the probe", () => {
    const verdict = fleetVerdict(summary({ verdict: "cannot_ingest", probe: probe("reachable", "2026-12-03T11:00:00Z") }), null, null);
    expect(verdict.label).toBe("Ingest unavailable");
  });
});

describe("recordedHealthVerdict", () => {
  it.each([
    [summary(), null],
    [summary({ probe: probe("down", "2026-12-03T09:00:00Z") }), "down"],
    [summary({ probe: probe("degraded", "2026-12-03T09:00:00Z") }), "degraded"],
    [summary({ probe: probe("reachable", "2026-12-03T09:00:00Z") }), "empty"],
    [summary({ verdict: "operational", probe: probe("reachable", "2026-12-03T09:00:00Z") }), "operational"],
    [summary({ verdict: "cannot_ingest" }), "ingest_unavailable"],
  ])("maps the recorded state to the live vocabulary (%#)", (row, expected) => {
    expect(recordedHealthVerdict(row)).toBe(expected);
  });
});
