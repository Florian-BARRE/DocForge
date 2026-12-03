// ====== Code Summary ======
// The fleet card's health verdict, from two sources: the LIVE probe the list page runs per card
// (`GET .../health`, freshest) and, until it resolves or when it fails, the last probe RECORDED by the
// server for the collection's current blobs (the list row's `health` summary, served with its date).
// The card thus shows a real result and its age at once instead of "Checking…", and never calls a
// collection ready without a probe: no recorded probe reads "Not checked".

import type { CollectionHealth, CollectionHealthSummary, CollectionListVerdictValue } from "../../api/collections";
import type { ChipTone } from "../../components/Chip";
import { probeVerdict, type HealthVerdict } from "./collectionHealth";
import { humanizeRelativeTime } from "./relativeTime";

/** A card verdict plus the short "when was this checked" line shown next to its label. */
export interface FleetVerdict extends HealthVerdict {
  checkedLabel: string;
}

// The recorded verdicts read like the live ones: `unchecked` is NEUTRAL (dim), never a fault and
// never "ready"; `cannot_ingest` is the list's name for the live `ingest_unavailable`.
const TONE_BY_LIST_VERDICT: Record<CollectionListVerdictValue, ChipTone> = {
  operational: "ok",
  empty: "dim",
  unchecked: "dim",
  cannot_ingest: "warn",
  degraded: "warn",
  down: "error",
};

const LABEL_BY_LIST_VERDICT: Record<CollectionListVerdictValue, string> = {
  operational: "Operational",
  empty: "Empty",
  unchecked: "Not checked",
  cannot_ingest: "Ingest unavailable",
  degraded: "Degraded",
  down: "Down",
};

const DETAIL_BY_LIST_VERDICT: Record<CollectionListVerdictValue, string> = {
  operational: "Every provider answered at the last check, and content is indexed.",
  empty: "Every provider answered at the last check; nothing is indexed yet.",
  unchecked: "No health check is recorded for this configuration yet.",
  cannot_ingest: "The ingestion pipeline is structurally invalid — new documents cannot be ingested.",
  degraded: "A provider was unreachable at the last check; search still answered.",
  down: "Search could not be served at the last check (query embedder unreachable or search pipeline broken).",
};

/**
 * Resolve a fleet card's verdict: the live probe when it has answered, else the recorded one.
 *
 * @param summary - The list row's recorded health (verdict + `checked_at`, null when never probed).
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
  if (summary.checked_at === null && healthError) {
    return { ...probeVerdict(null, healthError), checkedLabel: "never checked" };
  }

  // 3. The recorded probe (or "Not checked"), with its age, while the live check runs or after it failed.
  const live = healthError ? `Live check failed — ${healthError}.` : "Checking live…";
  return {
    tone: TONE_BY_LIST_VERDICT[summary.verdict],
    label: LABEL_BY_LIST_VERDICT[summary.verdict],
    detail: `${DETAIL_BY_LIST_VERDICT[summary.verdict]} ${live}`,
    checkedLabel: summary.checked_at === null ? "checking…" : `checked ${humanizeRelativeTime(summary.checked_at)}`,
  };
}
