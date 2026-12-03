// ====== Code Summary ======
// Renders one import transfer's live state: a stage label + progress bar while it runs, an error
// chip on failure, and — once done — a link straight to the freshly created collection, with the
// provider keys the import brought in blank (a bundle never carries a key) listed for re-entry.
// A failed import that left an incomplete collection behind (kept, never deleted for the user) links
// to it so it can be checked or deleted. Polls via useTransfer; purely presentational otherwise.

import { useEffect, useRef } from "react";
import { Button } from "../../../components/Button";
import { Chip } from "../../../components/Chip";
import { useToast } from "../../../shell/toast";
import { theme } from "../../../theme";
import { TransferProgressBar } from "./TransferProgressBar";
import { secretsToReenter } from "./secretsToReenter";
import { useTransfer } from "./useTransfer";
import { useNavigate } from "../../../shell/navigation";

interface ImportProgressProps {
  transferId: string;
}

export function ImportProgress({ transferId }: ImportProgressProps) {
  const navigate = useNavigate();
  const toast = useToast();
  const { transfer, error } = useTransfer(transferId);

  // Fire the terminal toast exactly once per transfer, however many poll ticks land on it.
  const notifiedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!transfer || notifiedRef.current === transfer.transfer_id) return;
    if (transfer.status === "done") {
      notifiedRef.current = transfer.transfer_id;
      toast.success(`Collection “${transfer.collection_name ?? "imported"}” is ready`);
    } else if (transfer.status === "failed") {
      notifiedRef.current = transfer.transfer_id;
      toast.error(`Import failed — ${transfer.error ?? "unknown error"}`);
    }
  }, [transfer, toast]);

  const reenter = transfer ? secretsToReenter(transfer) : [];

  if (error) return <div style={{ color: theme.color.error, fontSize: theme.font.size.s }}>{error}</div>;
  if (!transfer) return <div style={{ color: theme.color.dim, fontSize: theme.font.size.s }}>uploading bundle…</div>;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: theme.space.xs }}>
      {transfer.status !== "failed" && (
        <>
          <div style={{ display: "flex", justifyContent: "space-between", fontSize: theme.font.size.s, color: theme.color.dim }}>
            <span>{transfer.stage ?? (transfer.status === "done" ? "done" : "starting…")}</span>
            <span style={{ fontFamily: theme.font.mono }}>{transfer.progress}%</span>
          </div>
          <TransferProgressBar progress={transfer.progress} status={transfer.status} />
        </>
      )}

      {transfer.status === "failed" && <Chip tone="error">Import failed — {transfer.error ?? "unknown error"}</Chip>}

      {transfer.status === "failed" && transfer.collection_id && (
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: theme.space.s, marginTop: theme.space.xs }}>
          <span style={{ color: theme.color.dim, fontSize: theme.font.size.s }}>
            The incomplete collection it created was kept: check it, and delete it if it is not wanted.
          </span>
          <Button
            size="sm"
            onClick={() => navigate({ name: "collection", collectionId: transfer.collection_id! })}
          >
            Open “{transfer.collection_name ?? "incomplete collection"}”
          </Button>
        </div>
      )}

      {transfer.status === "done" && transfer.collection_id && (
        <div style={{ display: "flex", alignItems: "center", gap: theme.space.s, marginTop: theme.space.xs }}>
          <Button
            variant="primary"
            size="sm"
            onClick={() => navigate({ name: "collection", collectionId: transfer.collection_id! })}
          >
            Open “{transfer.collection_name ?? "collection"}”
          </Button>
        </div>
      )}

      {transfer.status === "done" && reenter.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: theme.space.xs }}>
          <Chip tone="warn">{reenter.length === 1 ? "1 key to re-enter" : `${reenter.length} keys to re-enter`}</Chip>
          <div style={{ color: theme.color.dim, fontSize: theme.font.size.s, overflowWrap: "anywhere" }}>
            Exports never carry provider keys: enter these again in the collection settings before
            ingesting — {reenter.join(", ")}
          </div>
        </div>
      )}
    </div>
  );
}
