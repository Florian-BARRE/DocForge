// ====== Code Summary ======
// The six fleet-status tabs for Activity ▸ Jobs — a segmented filter (not distinct panels), same
// pattern as CollectionsToolbar's health filter / Auth Keys' Active-Revoked-All. The strip wraps on a
// phone so the Done and Failed triage tabs never hide off screen.

import { TabNav } from "../../components/TabNav";
import type { JobStatusValue } from "../../api/jobs";

/** `undefined` = no status filter (the "All" tab). */
export type JobFleetTab = "pending" | "running" | "waiting" | "done" | "failed" | "all";

export const TAB_STATUS: Record<JobFleetTab, JobStatusValue[] | undefined> = {
  pending: ["pending"],
  running: ["running"],
  waiting: ["waiting"],
  done: ["done"],
  failed: ["failed"],
  all: undefined,
};

const TABS: { key: JobFleetTab; label: string }[] = [
  { key: "all", label: "All" },
  { key: "pending", label: "Pending" },
  { key: "running", label: "Running" },
  { key: "waiting", label: "Waiting" },
  { key: "done", label: "Done" },
  { key: "failed", label: "Failed" },
];

interface JobStatusTabsProps {
  active: JobFleetTab;
  onSelect: (tab: JobFleetTab) => void;
}

export function JobStatusTabs({ active, onSelect }: JobStatusTabsProps) {
  return (
    <TabNav
      tabs={TABS}
      active={active}
      onSelect={onSelect}
      navId="all-jobs-status-filter"
      ariaLabel="Filter jobs by status"
      role="group"
      wrap
    />
  );
}
