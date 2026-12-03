# ====== Code Summary ======
# reap_stuck_transfers — the arq cron that clears orphaned collection transfers. A worker hard-killed
# (SIGKILL) or arq-timed-out mid export/import never runs the transfer task's ``except``, so its
# `collection_transfer` row stays RUNNING forever: the transfer GC never reclaims its staged bundle
# (GC sweeps only terminal, expired rows) and the UI shows an eternal spinner. The ingestion-job
# reaper does NOT cover this row (that one is document-scoped). This sibling sweep marks every RUNNING
# transfer whose ``updated_at`` froze past WORKER_TRANSFER_REAP_STALE_SECONDS as FAILED (via the
# TransferTrackerFacade), making it terminal + GC-reclaimable. Reuses WORKER_REAP_ENABLED as its
# master switch; idempotent (a reaped row no longer matches RUNNING, so a re-run/second worker is a
# no-op). A reaped IMPORT that had already created its collection left it half-imported: that
# collection is rolled back (best-effort, logged), so it neither lingers nor holds the name — unless
# someone wrote to it after the import was claimed (an upload, a config change, any audited write):
# then it is kept, logged, and the transfer's error says so, because deleting it would delete that
# work too.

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

    # A reaped import's half-built collection is rolled back unless it was written to meanwhile
    # (then kept and reported); one failure never stops the others.
    database = CONTEXT.database
    for transfer in reaped:
        if transfer.orphan_collection_id is None:
            continue
        try:
            if await database.transfer.discard_import(
                transfer.orphan_collection_id, transfer.started_at
            ):
                CONTEXT.logger.warning(
                    f"Rolled back collection {transfer.orphan_collection_id} left half-imported by "
                    f"reaped transfer {transfer.transfer_id}"
                )
            else:
                await database.transfer_tracker.mark_collection_kept(transfer.transfer_id)
        except Exception as exc:  # noqa: BLE001 — the next orphan must still be rolled back
            CONTEXT.logger.error(
                f"Could not roll back collection {transfer.orphan_collection_id} of reaped "
                f"transfer {transfer.transfer_id}: {exc}"
            )
    return ids


__all__ = ["reap_stuck_transfers"]
