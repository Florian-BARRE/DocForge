// ====== Code Summary ======
// The document Summary tab's wait block: shown for a waiting document with its job's wait (reason,
// resume time, a "View jobs" link to the collection's Jobs tab), nothing for any other status.

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { DocumentDetail } from "../../../api/explorer";
import { NavigateProvider } from "../../../shell/navigation";
import { DocumentWaitBanner } from "./DocumentWaitBanner";

function documentFixture(overrides: Partial<DocumentDetail>): DocumentDetail {
  return {
    id: "doc-1", collection_id: "col-1", filename: "annual-report.pdf", status: "waiting",
    wait: { reason: "schedule_window", resume_at: new Date(Date.now() + 9 * 3600_000).toISOString(), count: 1, scope: {} },
    ...overrides,
  } as DocumentDetail;
}

describe("DocumentWaitBanner", () => {
  it("explains a waiting document and links to its collection's jobs", () => {
    const navigate = vi.fn();
    render(<NavigateProvider navigate={navigate}><DocumentWaitBanner document={documentFixture({})} collectionId="col-1" /></NavigateProvider>);

    expect(screen.getByText("Waiting for the allowed hours")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain("cancel its waiting job first");
    fireEvent.click(screen.getByText("View jobs"));
    expect(navigate).toHaveBeenCalledWith({ name: "collection-activity", collectionId: "col-1" });
  });

  it("renders nothing for another status or without a wait", () => {
    const { container } = render(
      <NavigateProvider navigate={vi.fn()}>
        <DocumentWaitBanner document={documentFixture({ status: "processing" })} collectionId="col-1" />
        <DocumentWaitBanner document={documentFixture({ wait: null })} collectionId="col-1" />
      </NavigateProvider>,
    );
    expect(container.textContent).toBe("");
  });
});
