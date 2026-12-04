// ====== Code Summary ======
// The "why it waits" block of a parked job — shared by the job detail page and the document's
// Summary tab (a waiting document carries its job's `wait`). Leads with the plain reason and the
// resume time, then the facts (waiting since, wait count, stage, model) and what happens next: the
// job resumes by itself, keeps the stages it already finished, and fails after 14 days of waiting.
// Info tone (live, not working): never the running accent, never a warning. `action` is the caller's
// own control (the job's Cancel, the document's "View jobs").

import type { ReactNode } from "react";
import { formatResumeAt, waitReasonSentence, type JobWait } from "../../api/jobs";
import { theme } from "../../theme";
import { formatDateTime } from "../../utils/format";
import { humanizeStageId } from "./stageLabels";

const TITLE_BY_REASON: Record<string, string> = {
  provider_quota: "Waiting for the provider's quota",
  provider_busy: "Waiting for a busy provider",
  schedule_window: "Waiting for the allowed hours",
};

interface WaitNoticeProps {
  wait: JobWait;
  /** The caller's control, shown at the right of the title (wraps under it on a narrow screen). */
  action?: ReactNode;
  /** A caller's own closing line (the document page's "cancel before re-ingesting"). */
  note?: ReactNode;
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <span style={{ display: "inline-flex", gap: theme.space.xs, alignItems: "baseline" }}>
      <span style={{ color: theme.color.mute, fontSize: theme.font.size.xs }}>{label}</span>
      <span style={{ color: theme.color.text, fontSize: theme.font.size.s, fontWeight: theme.font.weight.semibold }}>{value}</span>
    </span>
  );
}

export function WaitNotice({ wait, action, note }: WaitNoticeProps) {
  const now = new Date();
  const resumesAt = wait.resume_at ? formatResumeAt(wait.resume_at, now) : null;
  // The same date-time format as the job's started/finished times on the same page.
  const since = wait.since ? formatDateTime(wait.since) : null;
  const model = wait.scope?.model;
  return (
    <div
      role="status"
      style={{
        display: "flex", flexDirection: "column", gap: theme.space.s,
        background: theme.color.infoSoft, border: `1px solid ${theme.color.line}`,
        borderLeft: `3px solid ${theme.color.info}`,
        borderRadius: theme.radius.l, padding: theme.space.l,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: theme.space.s, flexWrap: "wrap" }}>
        <span style={{ fontFamily: theme.font.display, fontWeight: theme.font.weight.bold, fontSize: theme.font.size.l, color: theme.color.infoStrong }}>
          {TITLE_BY_REASON[wait.reason] ?? "Waiting for the provider"}
        </span>
        {action}
      </div>
      <div style={{ color: theme.color.text, fontSize: theme.font.size.s }}>
        {waitReasonSentence(wait)}{" "}
        {resumesAt ? <>It resumes by itself at <strong>{resumesAt}</strong>.</> : "It resumes by itself."}
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: `${theme.space.xs}px ${theme.space.l}px` }}>
        {since && <Fact label="waiting since" value={since} />}
        <Fact label="wait" value={`#${wait.count}`} />
        {wait.stage && <Fact label="stopped in" value={humanizeStageId(wait.stage)} />}
        {model && <Fact label="model" value={model} />}
      </div>
      <div style={{ color: theme.color.dim, fontSize: theme.font.size.xs }}>
        The stages already finished are kept. A job still waiting 14 days after its first wait fails.
        {note && <> {note}</>}
      </div>
    </div>
  );
}
