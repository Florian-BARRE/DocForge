// ====== Code Summary ======
// The document Summary tab's "why it is not ingested yet" block for a WAITING document: the shared
// WaitNotice (reason, resume time, facts) over the `wait` the document carries from its parked job,
// with a link to the collection's Jobs tab, where the job can be opened or cancelled (a document does
// not carry its job id). Re-ingesting now needs that cancel first: the notice says so. Renders nothing for any other status, or a waiting document without a wait.

import type { DocumentDetail } from "../../../api/explorer";
import { WaitNotice } from "../../../components/trace/WaitNotice";
import { useNavigate } from "../../../shell/navigation";
import { theme } from "../../../theme";

interface DocumentWaitBannerProps {
  document: DocumentDetail;
  collectionId: string;
}

export function DocumentWaitBanner({ document, collectionId }: DocumentWaitBannerProps) {
  const navigate = useNavigate();
  if (document.status !== "waiting" || !document.wait) return null;

  return (
    <WaitNotice
      wait={document.wait}
      note="To re-ingest it now, cancel its waiting job first (View jobs)."
      action={
        <button
          onClick={() => navigate({ name: "collection-activity", collectionId })}
          style={{
            background: "none", border: `1px solid ${theme.color.info}`, color: theme.color.infoStrong,
            borderRadius: theme.radius.s, padding: "4px 10px", fontSize: theme.font.size.xs, cursor: "pointer",
          }}
        >
          View jobs
        </button>
      }
    />
  );
}
