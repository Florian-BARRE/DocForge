# ====== Code Summary ======
# JobLostQueueOps — the lost-queued side of the jobs façade. A PENDING job whose queue message is gone
# (Redis restarted without persistence, or arq expired the message before a worker took it) is never
# picked up, never reaped (every other reap pass is RUNNING-only) and keeps its locks: the document's
# active-job lock, or the collection's rebuild lock. The worker's reaper lists the old PENDING rows
# here, checks them against the queue (Redis is the worker's concern, not the data layer's), then
# fails the ones the queue no longer carries: job FAILED, an ingest's document FAILED (re-ingestable),
# through the shared ``terminate`` restricted to a still-PENDING row, so a job a worker claimed
# meanwhile is never touched. Internal collaborator of JobsFacade.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.apis import JobApi
from shared_libs.services.db.postgresql.tables import DocumentStatus, JobStatus

# ====== Local Project Imports ======
from .job_reaper_ops import JobReaperOps

# The reason code stamped on a lost job (classified as an interrupted worker, publicly).
_LOST_FROM_QUEUE = "lost_from_queue"
# The fixed message recorded on a lost job: it names no internal detail.
_LOST_REASON = (
    "lost from the queue: the job's queue message disappeared before a worker took it (a queue "
    "restart or an expired message) — re-run it"
)


class JobLostQueueOps(LoggerClass):
    """List the queued jobs to check against the queue, and fail those it no longer carries."""

    def __init__(self, postgres: PostgresClient, reaper: JobReaperOps) -> None:
        """
        Args:
            postgres (PostgresClient): The database client.
            reaper (JobReaperOps): The owner of the shared ``terminate`` transition.
        """
        LoggerClass.__init__(self)
        self._postgres = postgres
        self._reaper = reaper

    async def list_pending_older_than(
        self, older_than_seconds: float, limit: int
    ) -> list[uuid.UUID]:
        """The ids of PENDING jobs older than ``older_than_seconds``, oldest first, at most ``limit``."""
        async with self._postgres.session() as session:
            return await JobApi.list_pending_older_than(session, older_than_seconds, limit)

    async def fail_lost_queued(self, job_ids: list[uuid.UUID]) -> list[uuid.UUID]:
        """
        Fail each job of ``job_ids`` that is STILL PENDING (one transaction): the queue lost it.

        Args:
            job_ids (list[uuid.UUID]): The PENDING jobs the queue no longer carries.

        Returns:
            list[uuid.UUID]: The jobs actually failed (a job claimed or cancelled meanwhile is skipped).
        """
        failed: list[uuid.UUID] = []
        async with self._postgres.session() as session:
            for job_id in job_ids:
                job = await self._reaper.terminate(
                    session,
                    job_id,
                    job_status=JobStatus.FAILED,
                    doc_status=DocumentStatus.FAILED,
                    reason=_LOST_REASON,
                    error_type=_LOST_FROM_QUEUE,
                    from_statuses=(JobStatus.PENDING,),
                )
                if job is not None:
                    failed.append(job_id)
        if failed:
            self.logger.warning(f"Failed {len(failed)} job(s) lost from the queue: {failed}")
        return failed


__all__ = ["JobLostQueueOps"]
