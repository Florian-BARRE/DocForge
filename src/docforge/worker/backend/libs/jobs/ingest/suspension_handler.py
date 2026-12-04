# ====== Code Summary ======
# SuspensionHandler — what the worker does with a run the engine suspended (RunSuspended: a provider
# quota exhausted until its reset, a busy provider, a schedule window still closed). Instead of failing:
#   1. KEEP: the job's resume memo is written (every paid output so far, ForEach items included), so
#      the resumed run is served them and never pays twice: each run keeps what it bought.
#   2. GUARD: a quota wait that kept no new paid output made no progress; ``wait_stalled`` counts them
#      in a row (a wait that kept something resets it, a busy-provider or schedule-window wait leaves
#      it). At the worker's limit the job fails ``provider_quota_no_progress`` (document re-ingestable)
#      instead of spending the quota until the 14-day ceiling.
#   3. PARK: the job goes RUNNING → WAITING (its document follows) through the conditional
#      ``mark_waiting``, driven to completion even through a hard cancel (shielded).
#   4. RESUME: a deferred arq task is queued for ``resume_at`` under the deterministic id the quota
#      resumer also uses (``QuotaResumer.enqueue_resume``), replaying force and the correlation id.
# A hard cancel while the memo is written fails the run like any hard cancel; one during or after the
# park leaves a WAITING job the quota resumer resumes. A refused park (a cooperative cancel requested
# meanwhile) honours the cancel; a job someone else ended is left alone. A queue error is logged and
# left to the quota resumer. The caller never re-raises a handled suspension (arq must not retry).

# ====== Standard Library Imports ======
import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# ====== Internal Project Imports ======
from shared_libs.observability import CorrelationContext
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.services.db.postgresql.apis.job_api import WaitingJob

# ====== Local Project Imports ======
from ..cancellation import JobCancelledError
from ..quota_resumer import QuotaResumer
from ..shielded_write import ShieldedTerminalWrite
from .failure_handler import FailureHandler
from .ingest_services import IngestServices

# The public reason code of a job failed for waiting without progress (a FailureCategory).
NO_PROGRESS = "provider_quota_no_progress"
# Its fixed message: it names no provider, URL or key.
_NO_PROGRESS_REASON = (
    "the provider quota this job waited for ran out again before the job could get any further, "
    "several times in a row — re-run it once the quota is available"
)


@dataclass(frozen=True, slots=True)
class SuspendedRun:
    """
    The run a suspension stopped, as the handler needs it.

    Attributes:
        document_id (str): The job's document (the resume task's first argument).
        job_id (uuid.UUID): The suspended job.
        force (bool): The run's ``force`` task argument, replayed by the resume task.
        replay_from (str | None): The replay stage (a replay failure keeps the document's status).
        stalled_before (int): ``job.wait_stalled`` when the run started.
        memo (Any | None): The job's resume memo (``RunMemo``), None when the cache is off.
    """

    document_id: str
    job_id: uuid.UUID
    force: bool
    replay_from: str | None
    stalled_before: int
    memo: Any | None


class SuspensionHandler:
    """Keep a suspended run's paid outputs, then park its job or fail it for waiting without progress."""

    def __init__(
        self,
        services: IngestServices,
        failures: FailureHandler,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """
        Args:
            services (IngestServices): The run's services (database, settings, logger).
            failures (FailureHandler): The terminal writes (cooperative and hard cancel).
            clock (Callable[[], datetime]): The current time (injected so a test can fix it).
        """
        self._services = services
        self._failures = failures
        self._clock = clock

    @staticmethod
    def stall_count(reason: QuotaWaitReason, kept: int, stalled_before: int) -> int:
        """
        The quota waits in a row without progress, this one included.

        Args:
            reason (QuotaWaitReason): Why the run stopped.
            kept (int): The new paid outputs the run kept for its resume.
            stalled_before (int): The count when the run started.

        Returns:
            int: 0 after a quota wait that kept something, +1 after one that kept nothing, unchanged
                after a wait that is not about the quota (a busy provider, a closed window).
        """
        if reason is not QuotaWaitReason.PROVIDER_QUOTA:
            return stalled_before
        return 0 if kept > 0 else stalled_before + 1

    async def on_suspended(
        self, ctx: dict[str, Any], run: SuspendedRun, suspended: RunSuspended
    ) -> None:
        """
        Keep the run's paid outputs, then park the job until ``resume_at`` or fail it (no progress).

        Args:
            ctx (dict[str, Any]): arq's context dict (``redis`` queues the resume task).
            run (SuspendedRun): The stopped run.
            suspended (RunSuspended): The engine's signal (reason, resume time, scope, stage).

        Raises:
            asyncio.CancelledError: The worker hard-cancelled the task meanwhile (after the job was
                failed, parked or left to the quota resumer).
        """
        # 1. Keep what the run paid for. Not shielded (it may be long): a hard cancel here is a hard
        #    cancel of the run, closed by the shared terminal write.
        try:
            kept = await run.memo.flush() if run.memo is not None else 0
        except asyncio.CancelledError:
            doc_uuid = uuid.UUID(run.document_id)
            await self._failures.on_hard_cancel(
                run.document_id, doc_uuid, run.job_id, run.replay_from
            )
            raise

        # 2. Waiting again without progress, too many times in a row: fail instead of burning quota.
        stalled = self.stall_count(suspended.reason, kept, run.stalled_before)
        if stalled >= self._services.settings.max_stalled_waits:
            await ShieldedTerminalWrite.complete(lambda: self._fail_no_progress(run, stalled))
            if run.memo is not None:
                await run.memo.discard()
            return

        # 3. Park the job (conditional: still running, no cancel requested), to completion.
        wait_count = await ShieldedTerminalWrite.complete(
            lambda: self._services.database.job_waits.mark_waiting(
                run.job_id,
                reason=suspended.reason.value,
                resume_at=suspended.resume_at,
                now=self._clock(),
                scope=suspended.scope or None,
                stage=suspended.stage,
                stalled=stalled,
            )
        )
        if wait_count is None:
            await self._on_refused(run.document_id, run.job_id)
            return
        self._services.logger.info(
            f"Ingestion of document {run.document_id} suspended ({suspended.reason.value}, stage "
            f"{suspended.stage}, {kept} new output(s) kept, stalled {stalled}); job {run.job_id} "
            f"resumes at {suspended.resume_at.isoformat()}"
        )

        # 4. Queue the deferred resume task; on any error the quota resumer is the fallback.
        job = WaitingJob(
            job_id=run.job_id,
            document_id=uuid.UUID(run.document_id),
            wait_count=wait_count,
            force=run.force,
            correlation_id=CorrelationContext.get(),
        )
        await self._queue_resume(ctx.get("redis"), job, suspended.resume_at)

    async def _fail_no_progress(self, run: SuspendedRun, stalled: int) -> None:
        """Fail the job (and a full run's document, re-ingestable) for waiting without progress."""
        self._services.logger.warning(
            f"Job {run.job_id} failed: {stalled} quota wait(s) in a row without progress"
        )
        await self._failures.mark_document_failed(uuid.UUID(run.document_id), run.replay_from)
        await self._services.database.jobs.mark_failed(
            run.job_id,
            error=_NO_PROGRESS_REASON,
            finished_at=self._clock(),
            error_type=NO_PROGRESS,
        )

    async def _on_refused(self, document_id: str, job_uuid: uuid.UUID) -> None:
        """The park was refused: honour a requested cancel, else leave the job to whoever ended it."""
        database, logger = self._services.database, self._services.logger
        if await database.jobs.is_cancel_requested(job_uuid):
            await self._failures.on_cooperative_cancel(
                document_id,
                job_uuid,
                JobCancelledError("cancel requested while the run was suspending"),
            )
            return
        logger.info(f"Job {job_uuid} was no longer running when its run suspended; left as is")

    async def _queue_resume(self, redis: Any, job: WaitingJob, resume_at: datetime) -> None:
        """Queue the resume task deferred to ``resume_at``; a failure is logged (the net resumes it)."""
        logger = self._services.logger
        if redis is None:
            logger.warning(f"No queue to defer job {job.job_id}; the quota resumer will resume it")
            return
        try:
            queued = await QuotaResumer.enqueue_resume(redis, job, defer_until=resume_at)
        except Exception as exc:
            logger.warning(
                f"Could not queue the resume of job {job.job_id} ({type(exc).__name__}); "
                f"the quota resumer will resume it"
            )
            return
        if not queued:
            logger.info(f"The resume task of job {job.job_id} is already queued")


__all__ = ["NO_PROGRESS", "SuspendedRun", "SuspensionHandler"]
