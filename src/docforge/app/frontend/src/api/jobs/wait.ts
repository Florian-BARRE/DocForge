// ====== Code Summary ======
// The wait of a parked job — the `JobWait` mirror of the backend model (set on a job, and on its
// document, only while the status is `waiting`) and its display helpers: the reason in plain words,
// the resume time ("14:30", "tomorrow 21:00", "Sat 5 Dec, 21:00") and the chip label "waiting until
// 14:30". Pure functions: `now` and the locale are parameters, so tests pin them.

/** The fixed wait reasons the server sends (`unknown` for a code it does not know). Open with
 *  `| string` like JobStatusValue, so a future reason degrades to the generic sentence. */
export type WaitReason = "provider_quota" | "provider_busy" | "schedule_window" | "unknown" | string;

/** Why and until when a WAITING job is parked; it resumes by itself at `resume_at`. */
export interface JobWait {
  /** The fixed reason code (never a provider message). */
  reason: WaitReason;
  /** When the job is due again (UTC ISO-8601). */
  resume_at?: string | null;
  /** When the job's FIRST wait started (the base of the 14-day ceiling). */
  since?: string | null;
  /** How many times the job waited, this wait included. */
  count: number;
  /** The pipeline stage the job stopped in. */
  stage?: string | null;
  /** What the wait is about — short codes and names only (`model`, `dimension`, `window`). */
  scope?: Record<string, string>;
}

const DAY_MS = 24 * 60 * 60 * 1000;

/** Short label of a reason, for chips and table cells. */
export function waitReasonLabel(reason: WaitReason): string {
  switch (reason) {
    case "provider_quota":
      return "provider quota used up";
    case "provider_busy":
      return "provider busy";
    case "schedule_window":
      return "outside allowed hours";
    default:
      return "waiting for the provider";
  }
}

/** The quota the wait is about, from its scope: "daily request quota", "per-minute token quota". */
function quotaName(scope: Record<string, string>): string {
  const window = scope.window === "day" ? "daily " : scope.window === "minute" ? "per-minute " : "";
  const dimension = scope.dimension === "tokens" ? "token " : scope.dimension === "requests" ? "request " : "";
  return `${window}${dimension}quota`;
}

/** Why the job waits, as one plain sentence (no provider message, only the scope's codes). */
export function waitReasonSentence(wait: Pick<JobWait, "reason" | "scope">): string {
  const scope = wait.scope ?? {};
  const model = scope.model ? ` for ${scope.model}` : "";
  switch (wait.reason) {
    case "provider_quota":
      return `The provider's ${quotaName(scope)}${model} is used up until it resets.`;
    case "provider_busy":
      return `The provider${model} is overloaded and asked to retry later.`;
    case "schedule_window":
      return `This collection may call its provider${model} only during its allowed hours, closed now.`;
    default:
      return "The job is waiting for its provider.";
  }
}

/** "14:30" today, "tomorrow 21:00", else "Sat 5 Dec, 21:00" — in the viewer's time zone. */
export function formatResumeAt(iso: string, now: Date = new Date(), locale?: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "—";
  const time = at.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const dayOffset = Math.floor((at.getTime() - startOfToday) / DAY_MS);
  if (dayOffset === 0) return time;
  if (dayOffset === 1) return `tomorrow ${time}`;
  const day = at.toLocaleDateString(locale, { weekday: "short", day: "numeric", month: "short" });
  return `${day}, ${time}`;
}

/** The status chip's label: "waiting until 14:30", "resuming…" once due, or "waiting". */
export function waitUntilLabel(wait: JobWait | null | undefined, now: Date = new Date(), locale?: string): string {
  if (!wait?.resume_at) return "waiting";
  if (new Date(wait.resume_at).getTime() <= now.getTime()) return "resuming…";
  return `waiting until ${formatResumeAt(wait.resume_at, now, locale)}`;
}
