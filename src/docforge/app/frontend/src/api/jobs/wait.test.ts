// ====== Code Summary ======
// The wait display helpers: the resume time relative to "now" (today, tomorrow, a later day), the
// chip label (until, resuming, no time), and the reason sentence built from the scope's codes only.

import { describe, expect, it } from "vitest";
import { formatResumeAt, waitReasonLabel, waitReasonSentence, waitUntilLabel, type JobWait } from "./wait";

const NOW = new Date(2026, 11, 4, 11, 0);
const at = (day: number, hour: number, minute: number) => new Date(2026, 11, day, hour, minute).toISOString();

function wait(overrides: Partial<JobWait> = {}): JobWait {
  return { reason: "provider_quota", resume_at: at(4, 14, 30), count: 1, scope: {}, ...overrides };
}

describe("formatResumeAt", () => {
  it("shows only the time for today", () => {
    expect(formatResumeAt(at(4, 14, 30), NOW, "en-GB")).toBe("14:30");
  });

  it("says tomorrow for the next day", () => {
    expect(formatResumeAt(at(5, 21, 0), NOW, "en-GB")).toBe("tomorrow 21:00");
  });

  it("gives the numeric date further away (no localised day name)", () => {
    expect(formatResumeAt(at(8, 9, 5), NOW, "en-GB")).toBe("08/12/2026 09:05");
  });

  it("never throws on a malformed instant", () => {
    expect(formatResumeAt("not a date", NOW)).toBe("—");
  });
});

describe("waitUntilLabel", () => {
  it("reads waiting until the resume time", () => {
    expect(waitUntilLabel(wait(), NOW, "en-GB")).toBe("waiting until 14:30");
  });

  it("reads resuming once the resume time has passed", () => {
    expect(waitUntilLabel(wait({ resume_at: at(4, 10, 0) }), NOW, "en-GB")).toBe("resuming…");
  });

  it("falls back to waiting without a resume time or a wait", () => {
    expect(waitUntilLabel(wait({ resume_at: null }), NOW)).toBe("waiting");
    expect(waitUntilLabel(null, NOW)).toBe("waiting");
  });
});

describe("waitReasonSentence", () => {
  it("names the quota and the model from the scope", () => {
    const sentence = waitReasonSentence(wait({ scope: { model: "openweight-medium", dimension: "requests", window: "day" } }));
    expect(sentence).toBe("The provider's daily request quota for openweight-medium is used up until it resets.");
  });

  it("explains the allowed hours and a busy provider", () => {
    expect(waitReasonSentence(wait({ reason: "schedule_window" }))).toContain("allowed hours");
    expect(waitReasonSentence(wait({ reason: "provider_busy" }))).toContain("overloaded");
  });

  it("degrades an unknown or future reason to the generic sentence and label", () => {
    expect(waitReasonSentence(wait({ reason: "unknown" }))).toBe("The job is waiting for its provider.");
    expect(waitReasonLabel("some_future_reason")).toBe("waiting for the provider");
  });
});
