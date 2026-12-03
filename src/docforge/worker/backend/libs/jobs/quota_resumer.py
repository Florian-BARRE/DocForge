# ====== Code Summary ======
# QuotaResumer — the safety net of the WAITING state, run by the reaper's cron. A job parked on an
# exhausted provider quota is resumed by its own deferred arq task (queued with a deterministic id,
# ``resume_task_id``). Two things the deferred task cannot do itself, done here:
#   1. EXPIRE: a job whose first wait started more than the ceiling ago (14 days) is failed
#      (``provider_quota_wait_expired``, its document FAILED, re-ingestable) instead of waiting forever.
#   2. RESUME: a due job (its resume time passed a grace ago) whose deferred task the queue no longer
#      carries (Redis restarted without persistence, an expired message) is queued again, under the
#      same deterministic id, so a task that does exist is never doubled (arq refuses a duplicate id).
# The queue is read through the bounded ArqQueueSnapshot the lost-queued pass already uses. Best
# effort and bounded: a Redis error skips the resume step for this tick (logged), never the expiry.

# ====== Standard Library Imports ======
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.services.db import Database
from shared_libs.services.db.postgresql.tables import JobKind

# ====== Local Project Imports ======
from .queue_snapshot import TRACKED_TASKS, ArqQueueSnapshot

# The longest a job may wait, counted from its first wait.
QUOTA_WAIT_CEILING = timedelta(days=14)
# How long past its resume time a job is left to its own deferred task before the net queues it.
_RESUME_GRACE = timedelta(minutes=2)
# Jobs expired, then resumed, per tick (bounded work; the next tick takes the rest).
_BATCH = 200


@dataclass(frozen=True, slots=True)
class QuotaResumerOutcome:
    """
    What one pass of the resumer did.

    Attributes:
        expired (list[uuid.UUID]): The jobs failed as past the wait ceiling.
        resumed (list[uuid.UUID]): The due jobs queued again (their deferred task was gone).
    """

    expired: list[uuid.UUID] = field(default_factory=list)
    resumed: list[uuid.UUID] = field(default_factory=list)


class QuotaResumer(LoggerClass):
    """Fail the waits past their ceiling and queue again the due waits the queue lost."""

    def __init__(self, database: Database, redis: Any, max_scan: int) -> None:
        """
        Args:
            database (Database): The data façade (its ``job_waits``).
            redis (Any): arq's Redis connection (``ctx["redis"]``); None skips the resume step.
            max_scan (int): The largest arq queue read; a deeper one skips the resume step.
        """
        LoggerClass.__init__(self)
        self._database = database
        self._redis = redis
        self._max_scan = max_scan

    @staticmethod
    def resume_task_id(job_id: uuid.UUID, wait_count: int) -> str:
        """
        The arq task id that resumes a job after its ``wait_count``-th wait.

        Deterministic, so the deferred task the worker queues when it parks the job and the task this
        net queues share it: arq refuses the second while the first exists. A new wait gets a new id.

        Args:
            job_id (uuid.UUID): The parked job.
            wait_count (int): Its wait number (1 for its first wait).

        Returns:
            str: The task id.
        """
        return f"docforge:resume:{job_id}:{wait_count}"

    async def run(self, now: datetime) -> QuotaResumerOutcome:
        """
        One pass: expire the waits past the ceiling, then queue again the due waits the queue lost.

        Args:
            now (datetime): The current time (timezone-aware).

        Returns:
            QuotaResumerOutcome: The jobs expired and the jobs queued again.
        """
        # 1. Expire first: a job past the ceiling is never resumed.
        expired = await self._database.job_waits.expire(now - QUOTA_WAIT_CEILING, _BATCH)
        # 2. Due jobs, almost always none, so the queue is read only when needed.
        due = await self._database.job_waits.list_due(now - _RESUME_GRACE, _BATCH)
        if not due or self._redis is None:
            return QuotaResumerOutcome(expired=expired)
        carried = await self._carried()
        if carried is None:
            return QuotaResumerOutcome(expired=expired)
        # 3. Queue again each due job whose deferred task is gone, under its deterministic id.
        resumed: list[uuid.UUID] = []
        for job in due:
            if str(job.job_id) in carried:
                continue
            if await self._enqueue(job.job_id, job.document_id, job.wait_count):
                resumed.append(job.job_id)
        if resumed:
            self.logger.warning(
                f"Queued {len(resumed)} waiting job(s) again (their resume task was lost): {resumed}"
            )
        return QuotaResumerOutcome(expired=expired, resumed=resumed)

    async def _carried(self) -> set[str] | None:
        """The job-row ids the queue carries, or None when it cannot be read this tick (logged)."""
        try:
            carried = await ArqQueueSnapshot(self._redis, self._max_scan).tracked_job_ids()
        except Exception as exc:
            self.logger.warning(f"Quota resume skipped: the queue could not be read ({exc})")
            return None
        if carried is None:
            self.logger.warning(
                f"Quota resume skipped: the queue holds more than {self._max_scan} jobs"
            )
        return carried

    async def _enqueue(self, job_id: uuid.UUID, document_id: uuid.UUID, wait_count: int) -> bool:
        """Queue the resume task of one job; False when arq already holds that id or it failed."""
        try:
            queued = await self._redis.enqueue_job(
                TRACKED_TASKS[JobKind.INGEST],
                str(document_id),
                str(job_id),
                _job_id=self.resume_task_id(job_id, wait_count),
            )
        except Exception as exc:
            self.logger.warning(f"Could not queue waiting job {job_id} again ({exc})")
            return False
        return queued is not None


__all__ = ["QUOTA_WAIT_CEILING", "QuotaResumer", "QuotaResumerOutcome"]
