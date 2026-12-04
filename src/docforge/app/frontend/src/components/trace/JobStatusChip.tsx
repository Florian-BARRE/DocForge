// ====== Code Summary ======
// Status-to-tone mapping for both a job's own status (pending/running/waiting/done/failed) and a
// job stage event's status string — a shared primitive (components/trace/) used by the monitoring
// feature (JobRow, JobDetailPage) and JobEventItem, which the document explorer's Trace tab
// also renders. A waiting job given its `wait` reads "waiting until 14:30", its reason as the title.

import { waitReasonSentence, waitUntilLabel, type JobWait } from "../../api/jobs";
import { Chip, type ChipTone } from "../../components/Chip";

const TONE_BY_STATUS: Record<string, ChipTone> = {
  pending: "warn",
  queued: "warn",
  running: "accent",
  // A parked job (or the stage it stopped in): live but not working, never the running accent.
  waiting: "info",
  done: "ok",
  success: "ok",
  failed: "error",
  error: "error",
  skipped: "dim",
  cancelled: "skip",
};

interface JobStatusChipProps {
  status: string;
  /** The job's wait — turns a `waiting` chip into "waiting until 14:30" with its reason as title. */
  wait?: JobWait | null;
}

export function JobStatusChip({ status, wait }: JobStatusChipProps) {
  const tone = TONE_BY_STATUS[status] ?? "dim";
  if (status === "waiting" && wait) {
    return <Chip tone={tone} title={waitReasonSentence(wait)}>{waitUntilLabel(wait)}</Chip>;
  }
  return <Chip tone={tone}>{status}</Chip>;
}
