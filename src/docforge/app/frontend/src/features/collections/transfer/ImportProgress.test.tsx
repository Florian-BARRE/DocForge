// ====== Code Summary ======
// ImportProgress once an import is over: the keys the bundle carried masked (imported blank) are
// listed for re-entry, and nothing is shown when the import brought every key it needs; a failed
// import that kept its incomplete collection links to it, one that left none does not.

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { TransferStatus } from "../../../api/transfers";
import { NavigateProvider } from "../../../shell/navigation";
import { ToastProvider } from "../../../shell/toast";
import { ImportProgress } from "./ImportProgress";

vi.mock("./useTransfer", () => ({ useTransfer: vi.fn() }));

const { useTransfer } = await import("./useTransfer");

function doneImport(counts: Record<string, unknown>): TransferStatus {
  return {
    transfer_id: "t-1", kind: "import", status: "done", progress: 100, stage: "done", counts,
    error: null, collection_id: "c-1", collection_name: "Imported", size_bytes: null,
    format_version: null, dense_dim: null, expires_at: null, started_at: null, finished_at: null,
    created_at: "2026-12-03T12:00:00Z", updated_at: "2026-12-03T12:00:00Z",
  };
}

function renderWith(transfer: TransferStatus) {
  vi.mocked(useTransfer).mockReturnValue({ transfer, error: null } as ReturnType<typeof useTransfer>);
  render(<ToastProvider><NavigateProvider navigate={vi.fn()}><ImportProgress transferId="t-1" /></NavigateProvider></ToastProvider>);
}

describe("ImportProgress", () => {
  it("lists the keys to re-enter after a done import", () => {
    renderWith(doneImport({ documents: 1, secrets_to_reenter: ["pipeline.ctx.api_key", "pipeline.embed.dense.api_key"] }));

    expect(screen.getByText("2 keys to re-enter")).toBeInTheDocument();
    expect(screen.getByText(/pipeline\.ctx\.api_key, pipeline\.embed\.dense\.api_key/)).toBeInTheDocument();
    expect(screen.getByText("Open “Imported”")).toBeInTheDocument();
  });

  it("shows no re-entry notice when no key was imported blank", () => {
    renderWith(doneImport({ documents: 1 }));

    expect(screen.queryByText(/to re-enter/)).not.toBeInTheDocument();
  });

  it("links a failed import to the incomplete collection it kept", () => {
    renderWith({ ...doneImport({}), status: "failed", error: "import interrupted (cancelled)", collection_name: null });

    expect(screen.getByText(/incomplete collection it created was kept/)).toBeInTheDocument();
    expect(screen.getByText("Open “incomplete collection”")).toBeInTheDocument();
  });

  it("offers no link when a failed import kept nothing", () => {
    renderWith({ ...doneImport({}), status: "failed", error: "boom", collection_id: null });

    expect(screen.queryByText(/was kept/)).not.toBeInTheDocument();
  });
});
