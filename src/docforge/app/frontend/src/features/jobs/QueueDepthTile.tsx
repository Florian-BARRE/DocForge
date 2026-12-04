// ====== Code Summary ======
// "N pending / M running / K waiting" backlog tile — polls GET /jobs/queue while mounted so backlog building up
// (uploads outrunning the worker) is visible before it becomes a stall. Self-contained polling:
// independent of the jobs-list poll it sits above. Scoped to one collection's Activity tab when
// `collectionId` is given; omitted, it reads the FLEET-WIDE backlog (Home/Monitoring dashboards).

import { useState } from "react";
import { getQueueDepth, type QueueDepth } from "../../api/jobs";
import { theme } from "../../theme";
import { usePolling } from "../../hooks/usePolling";

const POLL_MS = 3000;

interface QueueDepthTileProps {
  /** Omit for the fleet-wide backlog across every collection. */
  collectionId?: string;
}

export function QueueDepthTile({ collectionId }: QueueDepthTileProps) {
  const [depth, setDepth] = useState<QueueDepth | null>(null);

  usePolling(
    () => getQueueDepth(collectionId),
    { intervalMs: POLL_MS, onData: setDepth },
    [collectionId],
  );

  if (!depth) return null;

  return (
    <div
      style={{
        display: "flex", flexWrap: "wrap", alignItems: "center", gap: theme.space.xl,
        background: theme.color.surface, border: `1px solid ${theme.color.line}`,
        borderRadius: theme.radius.l, boxShadow: theme.shadow.sm,
        padding: `${theme.space.s}px ${theme.space.l}px`, marginBottom: theme.space.l,
      }}
    >
      <span style={{ color: theme.color.dim, fontSize: theme.font.size.s }}>
        <span
          style={{
            fontFamily: theme.font.mono, fontSize: theme.font.size.xl, fontWeight: theme.font.weight.semibold,
            color: depth.pending > 0 ? theme.color.warn : theme.color.text, marginRight: theme.space.xs,
          }}
        >
          {depth.pending}
        </span>
        pending
      </span>
      <span style={{ color: theme.color.dim, fontSize: theme.font.size.s }}>
        <span
          style={{
            fontFamily: theme.font.mono, fontSize: theme.font.size.xl, fontWeight: theme.font.weight.semibold,
            color: depth.running > 0 ? theme.color.accent : theme.color.text, marginRight: theme.space.xs,
          }}
        >
          {depth.running}
        </span>
        running
      </span>
      {depth.waiting !== undefined && (
        <span style={{ color: theme.color.dim, fontSize: theme.font.size.s }} title="Parked until a provider quota (or the allowed hours) opens again — they resume by themselves.">
          <span
            style={{
              fontFamily: theme.font.mono, fontSize: theme.font.size.xl, fontWeight: theme.font.weight.semibold,
              color: depth.waiting > 0 ? theme.color.infoStrong : theme.color.text, marginRight: theme.space.xs,
            }}
          >
            {depth.waiting}
          </span>
          waiting
        </span>
      )}
    </div>
  );
}
