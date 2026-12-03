// ====== Code Summary ======
// State for the collections list turned fleet dashboard: loads the collection list, then fans out
// THREE cheap per-collection reads concurrently — the live health probe (verdict/parser/vector count/
// last ingest), a lightweight document-count query, and the job queue depth (pending/running) — updating
// each collection's slice INDEPENDENTLY as it resolves (progressive card population, never blocked on
// the slowest one). Until a card's live probe answers, its filter/sort verdict is the probe the server
// recorded for the collection (the list row's `health.probe`). Also owns the toolbar's derived state:
// text search (by name AND tag), a health-status filter, a tag filter (OR semantics — see
// `matchesTagFilter`), and a sort key.

import { useEffect, useMemo, useState } from "react";
import {
  getCollectionHealth,
  listCollections,
  type CollectionHealth,
  type CollectionListItem,
  type HealthVerdictValue,
} from "../../../api/collections";
import { queryDocuments } from "../../../api/corpus";
import { getQueueDepth } from "../../../api/jobs";
import { recordedHealthVerdict } from "../fleetVerdict";

export type FleetSortKey = "name" | "health" | "activity";
export type FleetHealthFilter = "all" | "attention" | "empty" | "operational";

/** Worse-first severity rank for the health sort — nothing known (no live answer, no recorded probe)
 *  sorts last. */
const HEALTH_RANK: Record<CollectionHealth["verdict"] | "unknown", number> = {
  down: 0,
  degraded: 1,
  ingest_unavailable: 1,
  empty: 3,
  operational: 4,
  unknown: 5,
};

interface FleetEntry {
  /** The list row — its `health` is the last RECORDED probe, shown until the live one answers. */
  collection: CollectionListItem;
  health: CollectionHealth | null;
  healthError: string | null;
  docCount: number | null;
  docCountError: string | null;
  /** Whether this collection owns at least one RUNNING job right now — drives the fleet card's
   *  avatar accent (orange is earned by activity, never a static at-rest mark). Defaults to false
   *  while the queue-depth probe hasn't resolved yet — a card never guesses "active". */
  jobRunning: boolean;
}

/** The verdict a card is filtered and sorted by: the live probe once it answered, else the probe the
 *  server recorded for the collection's current blobs (null = nothing known yet). */
function effectiveVerdict(entry: FleetEntry): HealthVerdictValue | null {
  return entry.health?.verdict ?? recordedHealthVerdict(entry.collection.health);
}

function matchesHealthFilter(filter: FleetHealthFilter, verdict: HealthVerdictValue | null): boolean {
  if (filter === "all") return true;
  if (verdict === null) return false; // nothing known yet: only ever shown under "All".
  if (filter === "operational") return verdict === "operational";
  if (filter === "empty") return verdict === "empty";
  return verdict === "down" || verdict === "degraded" || verdict === "ingest_unavailable";
}

/** OR semantics: a collection matches once it carries ANY of the selected tags — picked over AND
 *  because tags here are exploratory groupings (e.g. "finance", "q3"), not a narrowing facet set;
 *  requiring ALL of them would make picking a second tag almost always empty the list. */
function matchesTagFilter(selectedTags: string[], tags: string[]): boolean {
  if (selectedTags.length === 0) return true;
  return selectedTags.some((tag) => tags.includes(tag));
}

/**
 * Load and derive the fleet dashboard's state.
 *
 * @param initialHealthFilter - The health filter to start on (a deep-linked `View.health` preset,
 *   see shell/view.ts). Re-applied whenever it changes — the same mounted page instance is reused
 *   across preset changes, so only a prop change (not a remount) signals that the user picked a
 *   different preset.
 */
export function useCollectionsFleet(initialHealthFilter: FleetHealthFilter = "all") {
  const [collections, setCollections] = useState<CollectionListItem[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [healthById, setHealthById] = useState<Record<string, CollectionHealth>>({});
  const [healthErrorById, setHealthErrorById] = useState<Record<string, string>>({});
  const [docCountById, setDocCountById] = useState<Record<string, number>>({});
  const [docCountErrorById, setDocCountErrorById] = useState<Record<string, string>>({});
  const [runningById, setRunningById] = useState<Record<string, boolean>>({});

  const [searchQuery, setSearchQuery] = useState("");
  const [sortKey, setSortKey] = useState<FleetSortKey>("name");
  const [healthFilter, setHealthFilter] = useState<FleetHealthFilter>(initialHealthFilter);
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  useEffect(() => setHealthFilter(initialHealthFilter), [initialHealthFilter]);

  const load = () => {
    setLoadError(null);
    setHealthById({});
    setHealthErrorById({});
    setDocCountById({});
    setDocCountErrorById({});
    setRunningById({});
    listCollections()
      .then(setCollections)
      .catch((e) => setLoadError(e instanceof Error ? e.message : String(e)));
  };
  useEffect(load, []);

  // Fan out the three per-card probes CONCURRENTLY across every collection, each settling
  // independently — a slow/unreachable provider on one collection never stalls the rest of the grid.
  useEffect(() => {
    if (!collections) return;
    for (const c of collections) {
      getCollectionHealth(c.id)
        .then((h) => setHealthById((prev) => ({ ...prev, [c.id]: h })))
        .catch((e) => setHealthErrorById((prev) => ({ ...prev, [c.id]: e instanceof Error ? e.message : String(e) })));
      queryDocuments(c.id, { pagination: { limit: 1, offset: 0 } })
        .then((r) => setDocCountById((prev) => ({ ...prev, [c.id]: r.total })))
        .catch((e) => setDocCountErrorById((prev) => ({ ...prev, [c.id]: e instanceof Error ? e.message : String(e) })));
      // Silent on failure — an unresolved queue-depth probe just keeps the card's avatar steel,
      // never a fault worth surfacing on top of the health/doc-count errors above.
      getQueueDepth(c.id)
        .then((depth) => setRunningById((prev) => ({ ...prev, [c.id]: depth.running > 0 })))
        .catch(() => {});
    }
  }, [collections]);

  const entries: FleetEntry[] = useMemo(() => {
    if (!collections) return [];
    return collections.map((collection) => ({
      collection,
      health: healthById[collection.id] ?? null,
      healthError: healthErrorById[collection.id] ?? null,
      docCount: docCountById[collection.id] ?? null,
      docCountError: docCountErrorById[collection.id] ?? null,
      jobRunning: runningById[collection.id] ?? false,
    }));
  }, [collections, healthById, healthErrorById, docCountById, docCountErrorById, runningById]);

  // The tag vocabulary offered by the filter — derived from whatever the loaded fleet actually
  // carries (never a hardcoded list), sorted for a stable render.
  const availableTags: string[] = useMemo(() => {
    if (!collections) return [];
    const seen = new Set<string>();
    for (const c of collections) for (const tag of c.tags) seen.add(tag);
    return [...seen].sort((a, b) => a.localeCompare(b));
  }, [collections]);

  const visibleEntries: FleetEntry[] = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    const filtered = entries.filter((e) => {
      if (query) {
        // The name box also matches a tag containing the query — a collection is just as findable
        // by its label as by its name.
        const nameMatch = e.collection.name.toLowerCase().includes(query);
        const tagMatch = e.collection.tags.some((tag) => tag.toLowerCase().includes(query));
        if (!nameMatch && !tagMatch) return false;
      }
      if (!matchesTagFilter(selectedTags, e.collection.tags)) return false;
      return matchesHealthFilter(healthFilter, effectiveVerdict(e));
    });

    const rank = (e: FleetEntry) => HEALTH_RANK[effectiveVerdict(e) ?? "unknown"];
    const lastIngest = (e: FleetEntry) => e.health?.search.index.last_ingest_at;

    return [...filtered].sort((a, b) => {
      if (sortKey === "health") {
        const delta = rank(a) - rank(b);
        if (delta !== 0) return delta;
      } else if (sortKey === "activity") {
        const aTime = lastIngest(a), bTime = lastIngest(b);
        if (aTime && bTime) {
          const delta = new Date(bTime).getTime() - new Date(aTime).getTime();
          if (delta !== 0) return delta;
        } else if (aTime && !bTime) return -1;
        else if (!aTime && bTime) return 1;
      }
      return a.collection.name.localeCompare(b.collection.name);
    });
  }, [entries, searchQuery, healthFilter, selectedTags, sortKey]);

  return {
    collections, loadError, load,
    visibleEntries, totalCount: collections?.length ?? 0,
    searchQuery, setSearchQuery,
    sortKey, setSortKey,
    healthFilter, setHealthFilter,
    availableTags, selectedTags, setSelectedTags,
  };
}

export type { FleetEntry };
