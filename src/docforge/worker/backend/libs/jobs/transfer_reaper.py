# ====== Code Summary ======
# reap_stuck_transfers — the arq cron that clears orphaned collection transfers. A worker hard-killed
# (SIGKILL) or arq-timed-out mid export/import never runs the transfer task's ``except``, so its
# `collection_transfer` row stays RUNNING forever: the transfer GC never reclaims its staged bundle
# (GC sweeps only terminal, expired rows) and the UI shows an eternal spinner. The ingestion-job
# reaper does NOT cover this row (that one is document-scoped). This sibling sweep marks every RUNNING
# transfer whose ``updated_at`` froze past WORKER_TRANSFER_REAP_STALE_SECONDS as FAILED (via the
# TransferTrackerFacade), making it terminal + GC-reclaimable. Reuses WORKER_REAP_ENABLED as its
# master switch; idempotent (a reaped row no longer matches RUNNING, so a re-run/second worker is a
# no-op). A reaped IMPORT that had already created its collection left it incomplete: that collection
# is NEVER deleted here (someone may already use it); it stays tagged ``incomplete-import``, the
# transfer's error says it was kept, and the user deletes it if it is not wanted.

# ====== Standard Library Imports ======
from typing import Any

# ====== Internal Project Imports (worker) ======
from backend.context import CONTEXT


async def reap_stuck_transfers(ctx: dict[str, Any]) -> list[str]:
    """
    Fail RUNNING collection transfers stalled past the reap horizon (orphaned by a worker crash).

    Args:
        ctx (dict): arq's context dict (unused — services live on CONTEXT).

    Returns:
        list[str]: The reaped transfer ids (empty when reaping is disabled or nothing was stale).
    """
    settings = CONTEXT.jobs_settings.reaper
    # Belt-and-suspenders: the cron is not even registered when reaping is disabled (see app.py),
    # but a direct/scheduled call must still be a no-op rather than reaping behind the flag.
    if not settings.enabled:
        return []
    reaped = await CONTEXT.database.transfer_tracker.reap_stale(settings.transfer_stale_seconds)
    ids = [str(transfer.transfer_id) for transfer in reaped]
    if reaped:
        minutes = settings.transfer_stale_seconds // 60
        CONTEXT.logger.warning(
            f"Reaped {len(reaped)} stuck transfer(s) idle >{minutes}m "
            f"(presumed orphaned by a worker crash/hard-kill): {ids}"
        )

    # A reaped import's incomplete collection is kept and reported on its transfer, never deleted.
    for transfer in reaped:
        if transfer.incomplete_collection_id is None:
            continue
        try:
            await CONTEXT.database.transfer_tracker.mark_collection_kept(transfer.transfer_id)
            CONTEXT.logger.warning(
                f"Reaped import {transfer.transfer_id} left incomplete collection "
                f"{transfer.incomplete_collection_id}: kept (tagged incomplete-import) for the user"
            )
        except Exception as exc:  # noqa: BLE001 — the next transfer must still be reported
            CONTEXT.logger.error(
                f"Could not report the kept collection of reaped transfer {transfer.transfer_id}: "
                f"{exc}"
            )
    return ids


__all__ = ["reap_stuck_transfers"]
