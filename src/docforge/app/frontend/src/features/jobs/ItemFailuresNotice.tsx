// ====== Code Summary ======
// The job's item-failure warning on the Activity row and the job detail: a warning chip
// ("65/104 items failed") and, under it, one plain sentence per stage with its causes — visible text,
// not a tooltip, so it reads on a phone and by keyboard. Renders nothing when no item failed.

import { itemFailuresLabel, itemFailuresSentences, type JobItemFailures } from "../../api/jobs";
import { theme } from "../../theme";

interface ItemFailuresProps {
  failures: JobItemFailures | null | undefined;
}

/** The warning chip — "65/104 items failed". */
export function ItemFailuresChip({ failures }: ItemFailuresProps) {
  if (!failures || failures.failed === 0) return null;
  return (
    <span
      style={{
        color: theme.color.warn, background: theme.color.warnSoft, border: `1px solid ${theme.color.warn}`,
        fontSize: theme.font.size.xs, fontWeight: theme.font.weight.semibold,
        padding: "1px 7px", borderRadius: theme.radius.pill, whiteSpace: "nowrap",
      }}
    >
      {itemFailuresLabel(failures)}
    </span>
  );
}

/** The causes, one sentence per stage. */
export function ItemFailuresCauses({ failures }: ItemFailuresProps) {
  if (!failures || failures.failed === 0) return null;
  return (
    <div role="note" style={{ color: theme.color.warn, fontSize: theme.font.size.xs, overflowWrap: "anywhere" }}>
      {itemFailuresSentences(failures).map((sentence) => (
        <div key={sentence}>{sentence}</div>
      ))}
    </div>
  );
}
