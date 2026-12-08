// ====== Code Summary ======
// One job's compact summary row — reused by both JobFleetList (the Activity tabs' job lists) and
// WorkerCard (a worker's currently running jobs), since both work off the same JobStatus shape.

import { useState, type ReactNode } from "react";
import { isIngestJob, waitReasonSentence, type JobStatus } from "../../api/jobs";
import { JobKindChip } from "../../components/trace/JobKindChip";
import { JobStatusChip } from "../../components/trace/JobStatusChip";
import { theme } from "../../theme";
import { ItemFailuresCauses, ItemFailuresChip } from "./ItemFailuresNotice";
import { ItemProgressChip } from "./ItemProgressChip";
import { JobCancelControl } from "./JobCancelControl";
import { JobIdentity } from "./JobIdentity";
import { humanizeJobError } from "./jobErrorHumanize";
import { ProgressBar } from "./ProgressBar";
import { formatDateTime } from "../../utils/format";

interface JobRowProps {
  job: JobStatus;
  onClick: () => void;
  /** Applied to the row's own job when a cancel/stop/force call resolves — lets the parent's list
   *  reflect the new state immediately. */
  onUpdated: (patch: Partial<JobStatus>) => void;
  /** An extra row rendered at the bottom, below the started/finished timestamps — e.g. the fleet-
   *  wide All Jobs view's worker-attribution line (see features/jobs/WorkerAttributionLine.tsx).
   *  Omitted everywhere else, so every other JobRow caller renders byte-identically to before. */
  footer?: ReactNode;
}

function idleFor(updatedAt: string): string {
  const minutes = Math.floor((Date.now() - new Date(updatedAt).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m ago`;
}

export function JobRow({ job, onClick, onUpdated, footer }: JobRowProps) {
  const [hover, setHover] = useState(false);
  return (
    <div
      onClick={onClick}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      style={{
        background: theme.color.surface, border: `1px solid ${hover ? theme.color.accentLine : theme.color.line}`,
        borderRadius: theme.radius.l, padding: theme.space.m, cursor: "pointer",
        display: "flex", flexDirection: "column", gap: theme.space.s,
        boxShadow: hover ? theme.shadow.md : theme.shadow.sm,
        transform: hover ? "translateY(-1px)" : "none",
        transition: "transform .15s ease, box-shadow .15s ease, border-color .15s ease",
      }}
    >
      {/* Wraps on a narrow screen: the title keeps its line and the chips (a waiting job's
          "waiting until …" is long) move under it instead of truncating it. */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "flex-start", gap: theme.space.s }}>
        <div style={{ flex: "1 1 200px", minWidth: 0 }}>
          <JobIdentity job={job} />
        </div>
        <div style={{ marginLeft: "auto", display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "flex-end", gap: theme.space.xs }}>
          {!isIngestJob(job) && <JobKindChip kind={job.kind} />}
          <JobStatusChip status={job.status} wait={job.wait} />
          <ItemFailuresChip failures={job.item_failures} />
          {job.stalled && (
            <span
              title={`No progress since ${formatDateTime(job.updated_at)} — the worker reaper will fail it if it stays wedged.`}
              style={{
                color: theme.color.warn, background: theme.color.warnSoft,
                fontSize: theme.font.size.xs, fontWeight: theme.font.weight.semibold,
                padding: "1px 7px", borderRadius: theme.radius.pill, border: `1px solid ${theme.color.warn}`,
              }}
            >
              stalled · idle {idleFor(job.updated_at)}
            </span>
          )}
          {job.items_done !== null && job.items_total !== null && (
            <ItemProgressChip itemsDone={job.items_done} itemsTotal={job.items_total} />
          )}
          <span style={{ color: theme.color.dim, fontSize: theme.font.size.xs }}>attempt {job.attempt}</span>
          <JobCancelControl job={job} onUpdated={onUpdated} />
        </div>
      </div>
      <ProgressBar progress={job.progress} status={job.status} />
      <div style={{ display: "flex", justifyContent: "space-between", color: theme.color.dim, fontSize: theme.font.size.xs }}>
        <span>started: {formatDateTime(job.started_at)}</span>
        <span>finished: {formatDateTime(job.finished_at)}</span>
      </div>
      {job.status === "waiting" && job.wait && (
        <div style={{ color: theme.color.infoStrong, fontSize: theme.font.size.xs }}>{waitReasonSentence(job.wait)}</div>
      )}
      <ItemFailuresCauses failures={job.item_failures} />
      {job.error && (
        <div style={{ color: job.status === "failed" ? theme.color.error : theme.color.skip, fontSize: theme.font.size.xs }}>
          {humanizeJobError(job.error)}
        </div>
      )}
      {footer}
    </div>
  );
}
