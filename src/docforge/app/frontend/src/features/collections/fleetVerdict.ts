// ====== Code Summary ======
// The fleet card's health verdict, from two sources: the LIVE probe the list page runs per card
// (`GET .../health`, freshest) and, until it resolves or when it fails, the last probe RECORDED by the
// server for the collection's current blobs (the list row's `health.probe`, served with its date) read
// together with the row's structural verdict. The card thus shows a real result and its age at once
// instead of "Checking…", and never calls a collection ready without a probe: no recorded probe reads
// "Not checked". The same recorded state feeds the list's health filter and sort while the live probe
// is pending (`recordedHealthVerdict`).

import type { CollectionHealth, CollectionHealthSummary, HealthVerdictValue } from "../../api/collections";
import type { ChipTone } from "../../components/Chip";
import { probeVerdict, type HealthVerdict } from "./collectionHealth";
import { humanizeRelativeTime } from "./relativeTime";

/** A card verdict plus the short "when was this checked" line shown next to its label. */
export interface FleetVerdict extends HealthVerdict {
  checkedLabel: string;
}

/** What the list row says on its own: the structural verdict refined by the recorded probe. */
type RecordedState = "cannot_ingest" | "unchecked" | "down" | "degraded" | "empty" | "operational";

// `unchecked` is NEUTRAL (dim), never a fault and never "ready"; `cannot_ingest` is the list's name
// for the live `ingest_unavailable`.
const TONE: Record<RecordedState, ChipTone> = {
  operational: "ok",
  empty: "dim",
  unchecked: "dim",
  cannot_ingest: "warn",
  degraded: "warn",
  down: "error",
};

const LABEL: Record<RecordedState, string> = {
  operational: "Operational",
  empty: "Empty",
  unchecked: "Not checked",
  cannot_ingest: "Ingest unavailable",
  degraded: "Degraded",
  down: "Down",
};

const DETAIL: Record<RecordedState, string> = {
  operational: "Every provider answered at the last check, and content is indexed.",
  empty: "Every provider answered at the last check; nothing is indexed yet.",
  unchecked: "No health check is recorded for this configuration yet.",
  cannot_ingest: "The ingestion pipeline is structurally invalid — new documents cannot be ingested.",
  degraded: "A provider was unreachable at the last check; search still answered.",
  down: "Search could not be served at the last check (query embedder unreachable or search pipeline broken).",
};

// The recorded state in the live probe's vocabulary, for the filter/sort (`unchecked` has no live
// counterpart: it stays unresolved, like a pending probe).
const AS_LIVE: Record<RecordedState, HealthVerdictValue | null> = {
  operational: "operational",
  empty: "empty",
  unchecked: null,
  cannot_ingest: "ingest_unavailable",
  degraded: "degraded",
  down: "down",
};

/** Combine the structural verdict with the recorded probe: a broken pipeline first, then the probe. */
function recordedState(summary: CollectionHealthSummary): RecordedState {
  if (summary.verdict === "cannot_ingest") return "cannot_ingest";
  if (summary.probe === null) return "unchecked";
  if (summary.probe.outcome === "down") return "down";
  if (summary.probe.outcome === "degraded") return "degraded";
  if (summary.probe.outcome === "reachable") return summary.verdict === "operational" ? "operational" : "empty";
  return "unchecked"; // an outcome this client does not know yet: claim nothing
}

/**
 * The recorded verdict in the live probe's vocabulary — what the filter and sort use while a card's
 * live probe has not answered.
 *
 * @param summary - The list row's health summary.
 * @returns The matching live verdict, or null when nothing was recorded for the current blobs.
 */
export function recordedHealthVerdict(summary: CollectionHealthSummary): HealthVerdictValue | null {
  return AS_LIVE[recordedState(summary)];
}

/**
 * Resolve a fleet card's verdict: the live probe when it has answered, else the recorded one.
 *
 * @param summary - The list row's health (structural verdict + recorded probe, null when never probed).
 * @param health - The live probe, or null while it hasn't resolved (loading, or it failed).
 * @param healthError - Set when the live probe itself failed.
 * @returns The verdict to render, with its "checked …" age line.
 */
export function fleetVerdict(
  summary: CollectionHealthSummary,
  health: CollectionHealth | null,
  healthError: string | null,
): FleetVerdict {
  // 1. The live probe answered — the freshest truth, checked just now.
  if (health !== null) {
    return { ...probeVerdict(health, null), checkedLabel: `checked ${humanizeRelativeTime(health.checked_at)}` };
  }

  // 2. Never probed AND the live check failed — nothing is known: say so (never "ready").
  const state = recordedState(summary);
  if (state === "unchecked" && healthError) {
    return { ...probeVerdict(null, healthError), checkedLabel: "never checked" };
  }

  // 3. The recorded state (or "Not checked"), with its age, while the live check runs or after it failed.
  const live = healthError ? `Live check failed — ${healthError}.` : "Checking live…";
  return {
    tone: TONE[state],
    label: LABEL[state],
    detail: `${DETAIL[state]} ${live}`,
    checkedLabel: summary.probe === null ? "checking…" : `checked ${humanizeRelativeTime(summary.probe.checked_at)}`,
  };
}
