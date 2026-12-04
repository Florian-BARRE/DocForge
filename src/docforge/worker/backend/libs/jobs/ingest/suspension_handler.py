# ====== Code Summary ======
# SuspensionHandler — what the worker does with a run the engine suspended (RunSuspended: a provider
# quota exhausted until its reset, a schedule window still closed). Instead of failing the job:
#   1. PARK: the job goes RUNNING → WAITING (its document follows) with the signal's reason, resume
#      time, scope and stage, through the conditional ``mark_waiting``;
#   2. RESUME: a deferred arq task is queued for ``resume_at`` under the deterministic id the quota
#      resumer also uses (``QuotaResumer.enqueue_resume``), replaying the run's ``force`` and
#      correlation id. The resumed run claims the job again (WAITING → RUNNING) and walks the graph
#      from the start: the stages it finished are served by the stage cache.
# A refused park (a cooperative cancel requested meanwhile) honours the cancel; a job someone else
# ended is left alone. A queue error is logged, never raised: the quota resumer in the reaper's cron
# queues a due wait whose task is missing. The caller never re-raises (arq must not retry).

# ====== Standard Library Imports ======
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

# ====== Internal Project Imports ======
from shared_libs.observability import CorrelationContext
from shared_libs.pipelines.base import RunSuspended
from shared_libs.services.db.postgresql.apis.job_api import WaitingJob

# ====== Local Project Imports ======
from ..cancellation import JobCancelledError
from ..quota_resumer import QuotaResumer
from .failure_handler import FailureHandler
from .ingest_services import IngestServices


class SuspensionHandler:
    """Park a suspended ingest run (WAITING) and queue the deferred task that resumes it."""

    def __init__(
        self,
        services: IngestServices,
        failures: FailureHandler,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """
        Args:
            services (IngestServices): The run's services (database façade + worker logger).
            failures (FailureHandler): Honours a cooperative cancel that refused the park.
            clock (Callable[[], datetime]): The current time (injected so a test can fix it).
        """
        self._services = services
        self._failures = failures
        self._clock = clock

    async def on_suspended(
        self,
        ctx: dict[str, Any],
        document_id: str,
        job_uuid: uuid.UUID,
        force: bool,
        suspended: RunSuspended,
    ) -> None:
        """
        Park the job until ``suspended.resume_at`` and queue its resume task.

        Args:
            ctx (dict[str, Any]): arq's context dict (``redis`` queues the resume task).
            document_id (str): The job's document (the resume task's first argument).
            job_uuid (uuid.UUID): The suspended job.
            force (bool): The run's ``force`` task argument, replayed by the resume task.
            suspended (RunSuspended): The engine's signal (reason, resume time, scope, stage).
        """
        database, logger = self._services.database, self._services.logger

        # 1. Park the job (conditional: only a still-running job with no cancel requested).
        wait_count = await database.job_waits.mark_waiting(
            job_uuid,
            reason=suspended.reason.value,
            resume_at=suspended.resume_at,
            now=self._clock(),
            scope=suspended.scope or None,
            stage=suspended.stage,
        )
        if wait_count is None:
            await self._on_refused(document_id, job_uuid)
            return
        logger.info(
            f"Ingestion of document {document_id} suspended ({suspended.reason.value}, stage "
            f"{suspended.stage}); job {job_uuid} resumes at {suspended.resume_at.isoformat()}"
        )

        # 2. Queue the deferred resume task; on any error the quota resumer is the fallback.
        job = WaitingJob(
            job_id=job_uuid,
            document_id=uuid.UUID(document_id),
            wait_count=wait_count,
            force=force,
            correlation_id=CorrelationContext.get(),
        )
        await self._queue_resume(ctx.get("redis"), job, suspended.resume_at)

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


__all__ = ["SuspensionHandler"]
