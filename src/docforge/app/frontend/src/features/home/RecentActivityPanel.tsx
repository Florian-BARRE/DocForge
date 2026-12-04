// ====== Code Summary ======
// Overview cockpit panel — the last handful of fleet-wide jobs (newest first), each row linking
// straight into that job's detail. A LINK-through glance (capped rows), never a duplicate of the
// full Activity ▸ Jobs table; self-contained fetch+poll so one failing probe never blocks a sibling
// Overview panel/tile.

import { useState } from "react";
import { jobDisplayName, listJobsPage, type JobStatus } from "../../api/jobs";
import { JobStatusChip } from "../../components/trace/JobStatusChip";
import { theme } from "../../theme";
import { usePolling } from "../../hooks/usePolling";
import { useNavigate } from "../../shell/navigation";

const POLL_MS = 10000;
const MAX_ROWS = 6;

// Tiny local humanizer, deliberately duplicated rather than cross-imported.
function humanizeAgo(iso: string): string {
  const deltaSeconds = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (deltaSeconds < 60) return "just now";
  const deltaMinutes = Math.floor(deltaSeconds / 60);
  if (deltaMinutes < 60) return `${deltaMinutes}m ago`;
  const deltaHours = Math.floor(deltaMinutes / 60);
  if (deltaHours < 24) return `${deltaHours}h ago`;
  return `${Math.floor(deltaHours / 24)}d ago`;
}

interface RecentActivityRowProps {
  job: JobStatus;
}

function RecentActivityRow({ job }: RecentActivityRowProps) {
  const navigate = useNavigate();
  const go = () => navigate({ name: "job", collectionId: job.collection_id, jobId: job.job_id });
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={go}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } }}
      style={{
        display: "flex", flexDirection: "column", gap: 2, padding: `${theme.space.xs}px ${theme.space.s}px`,
        borderRadius: theme.radius.m, cursor: "pointer",
      }}
    >
      {/* Wraps on a narrow column: the chip ("waiting until …" is long) goes under the title. */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: theme.space.s }}>
        <span style={{ color: theme.color.text, fontSize: theme.font.size.s, fontWeight: theme.font.weight.semibold, overflowWrap: "anywhere", minWidth: 0 }}>
          {jobDisplayName(job)}
        </span>
        <JobStatusChip status={job.status} wait={job.wait} />
      </div>
      <span style={{ color: theme.color.mute, fontSize: theme.font.size.xs }}>
        {job.collection_name ?? "unknown collection"} · <span style={{ fontFamily: theme.font.mono }}>{humanizeAgo(job.updated_at)}</span>
      </span>
    </div>
  );
}

export function RecentActivityPanel() {
  const navigate = useNavigate();
  const [jobs, setJobs] = useState<JobStatus[] | null>(null);

  usePolling(
    () => listJobsPage({ limit: MAX_ROWS, order: "newest" }),
    { intervalMs: POLL_MS, onData: (page) => setJobs(page.jobs) },
    [],
  );

  return (
    <div
      style={{
        flex: 1, minWidth: "min(320px, 100%)", border: `1px solid ${theme.color.line}`, borderRadius: theme.radius.l,
        background: theme.color.surface, padding: theme.space.l, display: "flex", flexDirection: "column", gap: theme.space.s,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <span style={{ fontFamily: theme.font.display, fontWeight: theme.font.weight.bold, fontSize: theme.font.size.l, color: theme.color.text }}>
          Recent activity
        </span>
        <button
          type="button"
          onClick={() => navigate({ name: "activity", tab: "jobs" })}
          style={{ background: "none", border: "none", padding: 0, cursor: "pointer", color: theme.color.accentSafe, fontSize: theme.font.size.xs, textDecoration: "underline" }}
        >
          View all in Activity
        </button>
      </div>

      {!jobs ? (
        <span style={{ color: theme.color.mute, fontSize: theme.font.size.s }}>Loading recent jobs…</span>
      ) : jobs.length === 0 ? (
        <span style={{ color: theme.color.mute, fontSize: theme.font.size.s }}>No jobs have run yet.</span>
      ) : (
        jobs.map((job) => <RecentActivityRow key={job.job_id} job={job} />)
      )}
    </div>
  );
}
