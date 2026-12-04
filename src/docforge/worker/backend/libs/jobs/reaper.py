# ====== Code Summary ======
# reap_stuck_jobs — the arq cron that clears orphaned/wedged ingestion jobs. Two disjoint conditions:
# a DEAD-WORKER orphan (heartbeat stale/absent → worker_killed) recovered by reap_stale, and a
# LIVE-WORKER wedge (a job past its own job timeout while the worker keeps heartbeating →
# job_timeout_exceeded) recovered by reap_over_job_timeout — the job-level watchdog that closes the
# heartbeat veto's blind spot
# (an alive worker can hold a dead-wedged slot forever). Each fails the job FAILED with an attributed
# error_type + reason and releases its document to FAILED via the JobsFacade. It ALSO prunes crashed
# workers' stale heartbeats — a
# fleet-wide DELETE that used to run on every GET /jobs/workers/live and now belongs to this cron, so
# the read path is side-effect-free. A third pass fails the LOST-QUEUED jobs: PENDING rows older than
# the stale threshold whose message the arq queue no longer carries (Redis restarted without
# persistence, or an expired message) — never run, they kept their locks forever. A fourth pass is the
# safety net of the WAITING state (QuotaResumer): a wait past its ceiling fails, a due wait whose
# resume task the queue lost is queued again. No other pass ever sees a WAITING job (the heartbeat and
# over-timeout passes read RUNNING, the lost-queued pass PENDING). Guarded by WORKER_REAP_ENABLED;
# idempotent (a reaped row no longer matches RUNNING, PENDING or WAITING, a pruned heartbeat is
# already gone — a re-run or a second worker is a no-op).

# ====== Standard Library Imports ======
import uuid
from datetime import UTC, datetime
from typing import Any

# ====== Internal Project Imports (worker) ======
from backend.context import CONTEXT

# ====== Local Project Imports ======
from .queue_snapshot import ArqQueueSnapshot
from .quota_resumer import QuotaResumer

# Old PENDING rows checked against the queue per tick (bounded work; the next tick takes the rest).
_LOST_QUEUED_BATCH = 500
# The largest arq queue the lost-queued and quota-resume passes read (a deeper backlog skips them).
_LOST_QUEUED_MAX_SCAN = 50_000


async def reap_stuck_jobs(ctx: dict[str, Any]) -> list[str]:
    """
    Fail RUNNING jobs whose progress froze past the reap threshold (orphaned by a worker restart),
    and PENDING jobs the queue lost (never run, they would hold their locks forever).

    Args:
        ctx (dict): arq's context dict (its ``redis`` connection feeds the lost-queued pass;
            the other services live on CONTEXT).

    Returns:
        list[str]: The reaped job ids (empty when reaping is disabled or nothing was stale).
    """
    settings = CONTEXT.jobs_settings.reaper
    # Belt-and-suspenders: the cron is not even registered when reaping is disabled (see app.py),
    # but a direct/scheduled call must still be a no-op rather than reaping behind the flag.
    if not settings.enabled:
        return []
    # Two independent reap conditions, disjoint by worker-heartbeat freshness on the SAME cutoff
    # (WORKER_PRUNE_STALE_SECONDS), so a job lands in at most one:
    #
    # 1. DEAD-WORKER orphan (reap_stale → worker_killed): a job silent past WORKER_REAP_STALE_SECONDS
    #    whose worker heartbeat is stale/absent — the process is gone (crash / SIGKILL / OOM). A FRESH
    #    heartbeat vetoes this, so a long silent stage on a live worker is never reaped here.
    # 2. OVER-JOB-TIMEOUT wedge (reap_over_job_timeout → job_timeout_exceeded): a job on a LIVE worker
    #    (fresh heartbeat) whose total age blew past its per-collection effective job timeout + grace —
    #    a hung / runaway native stage arq's async cancel cannot kill. This is the job-LEVEL watchdog that
    #    closes the heartbeat veto's blind spot (an alive worker holding a dead-wedged slot forever).
    reaped: list[uuid.UUID] = await CONTEXT.database.jobs.reap_stale(
        settings.job_stale_seconds, settings.heartbeat_stale_seconds
    )
    if reaped:
        minutes = settings.job_stale_seconds // 60
        CONTEXT.logger.warning(
            f"Reaped {len(reaped)} stuck job(s) idle >{minutes}m on a lost worker "
            f"(worker_killed): {[str(job_id) for job_id in reaped]}"
        )

    over_job_timeout: list[uuid.UUID] = await CONTEXT.database.jobs.reap_over_job_timeout(
        settings.job_timeout_seconds,
        settings.over_job_timeout_grace_seconds,
        settings.heartbeat_stale_seconds,
        # A rebuild copies the whole collection: its budget is arq's hard per-job ceiling, not an
        # ingest timeout (reaping it early would lift its upload/reingest guards mid-copy).
        rebuild_job_timeout_seconds=settings.job_timeout_max_seconds,
    )
    if over_job_timeout:
        CONTEXT.logger.warning(
            f"Reaped {len(over_job_timeout)} over-job-timeout job(s) wedged on a live worker "
            f"(job_timeout_exceeded): {[str(job_id) for job_id in over_job_timeout]}"
        )
    reaped = reaped + over_job_timeout

    # Prune crashed workers' stale heartbeats here (moved off the GET /jobs/workers/live read path, so
    # a poll never triggers a fleet-wide DELETE). A cleanly-stopped worker already de-registered
    # itself; this clears the rest so the fleet view is not a graveyard.
    pruned = await CONTEXT.database.jobs.prune_stale_heartbeats(settings.heartbeat_stale_seconds)
    if pruned:
        CONTEXT.logger.info(f"Pruned {len(pruned)} stale worker heartbeat(s): {pruned}")

    # 3. LOST-QUEUED: PENDING rows whose queue message is gone are never run — fail them.
    reaped = reaped + await _reap_lost_queued(ctx.get("redis"), settings.job_stale_seconds)

    # 4. WAITING: fail the waits past their ceiling, queue again the due ones the queue lost.
    resumer = QuotaResumer(CONTEXT.database, ctx.get("redis"), _LOST_QUEUED_MAX_SCAN)
    outcome = await resumer.run(datetime.now(UTC))
    reaped = reaped + outcome.expired + outcome.cancelled
    return [str(job_id) for job_id in reaped]


async def _reap_lost_queued(redis: Any, older_than_seconds: float) -> list[uuid.UUID]:
    """
    Fail the PENDING jobs older than the threshold that the arq queue no longer carries.

    Best-effort: a Redis error skips the pass for this tick (logged), never the passes above.

    Args:
        redis (Any): arq's Redis connection (``ctx["redis"]``); None skips the pass.
        older_than_seconds (float): Minimum age of a PENDING row before it is checked.

    Returns:
        list[uuid.UUID]: The jobs failed as lost from the queue.
    """
    # 1. Old PENDING rows first: almost always none, so the queue is read only when needed.
    candidates = await CONTEXT.database.jobs.list_pending_older_than(
        older_than_seconds, _LOST_QUEUED_BATCH
    )
    if not candidates or redis is None:
        return []
    # 2. What the queue still carries (a deeper backlog than the cap is not scanned this tick).
    try:
        carried = await ArqQueueSnapshot(redis, _LOST_QUEUED_MAX_SCAN).tracked_job_ids()
    except Exception as exc:
        CONTEXT.logger.warning(f"Lost-queued pass skipped: the queue could not be read ({exc})")
        return []
    if carried is None:
        CONTEXT.logger.warning(
            f"Lost-queued pass skipped: the queue holds more than {_LOST_QUEUED_MAX_SCAN} jobs"
        )
        return []
    # 3. Fail the rows the queue lost (a row claimed or cancelled meanwhile is left alone).
    lost = [job_id for job_id in candidates if str(job_id) not in carried]
    if not lost:
        return []
    failed: list[uuid.UUID] = await CONTEXT.database.jobs.fail_lost_queued(lost)
    if failed:
        CONTEXT.logger.warning(
            f"Failed {len(failed)} queued job(s) lost from the queue (lost_from_queue): "
            f"{[str(job_id) for job_id in failed]}"
        )
    return failed


__all__ = ["reap_stuck_jobs"]
