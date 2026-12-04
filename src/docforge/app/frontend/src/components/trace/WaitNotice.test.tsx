// ====== Code Summary ======
// The shared "why it waits" block and the status chip of a waiting job: the chip reads "waiting
// until HH:MM" with the reason as its title; the notice shows the plain reason, the resume time, the
// facts and the caller's action, and renders the scope's model name only (codes, never a message).

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { JobWait } from "../../api/jobs";
import { JobStatusChip } from "./JobStatusChip";
import { WaitNotice } from "./WaitNotice";

const inTwoHours = new Date(Date.now() + 2 * 60 * 60 * 1000);
const WAIT: JobWait = {
  reason: "provider_quota",
  resume_at: inTwoHours.toISOString(),
  since: new Date(Date.now() - 60 * 60 * 1000).toISOString(),
  count: 2,
  stage: "enrich",
  scope: { model: "openweight-medium", dimension: "requests", window: "day" },
};

describe("JobStatusChip", () => {
  it("shows a waiting job's resume time and its reason as the title", () => {
    render(<JobStatusChip status="waiting" wait={WAIT} />);
    const chip = screen.getByText(/^waiting until /);
    expect(chip.closest("[title]")?.getAttribute("title")).toContain("daily request quota");
  });

  it("keeps the bare status without a wait, and for any other status", () => {
    render(<><JobStatusChip status="waiting" /><JobStatusChip status="running" wait={WAIT} /></>);
    expect(screen.getByText("waiting")).toBeTruthy();
    expect(screen.getByText("running")).toBeTruthy();
  });
});

describe("WaitNotice", () => {
  it("explains the wait, when it resumes, and shows the caller's action", () => {
    render(<WaitNotice wait={WAIT} action={<button>View jobs</button>} />);
    expect(screen.getByRole("status").textContent).toContain("daily request quota for openweight-medium");
    expect(screen.getByText(/It resumes by itself at/)).toBeTruthy();
    expect(screen.getByText("#2")).toBeTruthy();
    expect(screen.getByText("openweight-medium")).toBeTruthy();
    expect(screen.getByText("View jobs")).toBeTruthy();
  });

  it("still reads without a resume time, a stage or a scope", () => {
    render(<WaitNotice wait={{ reason: "unknown", count: 1 }} />);
    expect(screen.getByRole("status").textContent).toContain("The job is waiting for its provider. It resumes by itself.");
  });
});
