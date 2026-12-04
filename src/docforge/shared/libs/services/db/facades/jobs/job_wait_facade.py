# ====== Code Summary ======
# JobWaitFacade — the WAITING state of an ingest job, each call in its own transaction. The worker
# parks a running job whose provider quota is exhausted (``mark_waiting``); the quota resumer, in the
# reaper's cron, lists the parked jobs that are due (``list_due``) and fails the ones that waited past
# the ceiling (``expire``: job FAILED ``provider_quota_wait_expired``, its document FAILED, through
# the shared terminate restricted to a still-WAITING row) and cancels the ones whose cooperative
# cancel arrived after they parked (``cancel_requested``: job and document CANCELLED). The resume
# itself is the ordinary claim (``JobsFacade.mark_running`` admits WAITING with no cancel requested).
# Pure Postgres, via JobApi.

# ====== Standard Library Imports ======
import uuid
from datetime import datetime
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.apis.job_api import JobApi, WaitingJob
from shared_libs.services.db.postgresql.tables import DocumentStatus, JobStatus

# ====== Local Project Imports ======
from .job_reaper_ops import JobReaperOps

# The reason code stamped on a job whose wait lasted too long (a public failure category).
WAIT_EXPIRED = "provider_quota_wait_expired"
# The fixed message recorded on a cancelled wait.
_WAIT_CANCELLED_REASON = "cancelled while waiting for a provider quota"
# The fixed message recorded on an expired one: it names no provider, URL or key.
_WAIT_EXPIRED_REASON = (
    "the provider quota this job waited for did not open again within the longest allowed wait — "
    "re-run it once the quota is available"
)


class JobWaitFacade(LoggerClass):
    """Park an ingest job until its provider quota opens again; list the waits to resume or expire."""

    def __init__(self, postgres: PostgresClient) -> None:
        """
        Args:
            postgres (PostgresClient): The database client.
        """
        LoggerClass.__init__(self)
        self._postgres = postgres
        self._reaper = JobReaperOps(postgres)

    async def mark_waiting(
        self,
        job_id: uuid.UUID,
        *,
        reason: str,
        resume_at: datetime,
        now: datetime,
        scope: dict[str, Any] | None = None,
        stage: str | None = None,
        stalled: int = 0,
    ) -> int | None:
        """
        Park a RUNNING ingest job until ``resume_at`` (the document follows to WAITING).

        Args:
            job_id (uuid.UUID): The job to park.
            reason (str): The fixed reason code of the wait (never a provider message).
            resume_at (datetime): When the job is due again (timezone-aware).
            now (datetime): The current time (the start of the job's first wait).
            scope (dict[str, Any] | None): What the wait is about (codes and names only).
            stage (str | None): The stage the job stopped in.
            stalled (int): The quota waits in a row without a new kept paid output, this one included.

        Returns:
            int | None: The job's wait number when this call parked it (the deferred resume task's id
                is built from it); None when the job was no longer a running ingest job.
        """
        async with self._postgres.session() as session:
            wait_count = await JobApi.mark_waiting(
                session,
                job_id,
                reason=reason,
                resume_at=resume_at,
                now=now,
                scope=scope,
                stage=stage,
                stalled=stalled,
            )
        if wait_count is not None:
            self.logger.info(
                f"Job {job_id} waiting (reason={reason}, resume_at={resume_at.isoformat()}, "
                f"wait={wait_count})"
            )
        return wait_count

    async def list_due(self, due_before: datetime, limit: int) -> list[WaitingJob]:
        """The WAITING ingest jobs due at or before ``due_before``, oldest due first, at most ``limit``."""
        async with self._postgres.session() as session:
            return await JobApi.list_due_waiting(session, due_before, limit)

    async def expire(self, waiting_since_before: datetime, limit: int) -> list[uuid.UUID]:
        """
        Fail the WAITING jobs whose first wait started before the cutoff (one transaction).

        Each goes through the shared terminate restricted to a still-WAITING row: a job claimed or
        cancelled meanwhile is left alone.

        Args:
            waiting_since_before (datetime): The wait-ceiling cutoff (now minus the longest wait).
            limit (int): At most this many jobs per call (bounded work; the next tick takes the rest).

        Returns:
            list[uuid.UUID]: The jobs failed as ``provider_quota_wait_expired``.
        """
        async with self._postgres.session() as session:
            job_ids = await JobApi.list_wait_expired(session, waiting_since_before, limit)
        failed = await self._terminate(
            job_ids, JobStatus.FAILED, DocumentStatus.FAILED, _WAIT_EXPIRED_REASON, WAIT_EXPIRED
        )
        if failed:
            self.logger.warning(f"Failed {len(failed)} job(s) past the longest wait: {failed}")
        return failed

    async def cancel_requested(self, limit: int) -> list[uuid.UUID]:
        """
        Cancel the WAITING jobs whose cooperative cancel was requested after they parked.

        No worker holds a parked job to honour its flag, and the claim refuses it, so the cancel is
        carried out here: job and document CANCELLED, restricted to a still-WAITING row.

        Args:
            limit (int): At most this many jobs per call.

        Returns:
            list[uuid.UUID]: The jobs cancelled.
        """
        async with self._postgres.session() as session:
            job_ids = await JobApi.list_waiting_cancel_requested(session, limit)
        cancelled = await self._terminate(
            job_ids, JobStatus.CANCELLED, DocumentStatus.CANCELLED, _WAIT_CANCELLED_REASON, None
        )
        if cancelled:
            self.logger.info(f"Cancelled {len(cancelled)} waiting job(s) on request: {cancelled}")
        return cancelled

    async def _terminate(
        self,
        job_ids: list[uuid.UUID],
        job_status: JobStatus,
        doc_status: DocumentStatus,
        reason: str,
        error_type: str | None,
    ) -> list[uuid.UUID]:
        """Terminate each still-WAITING job of ``job_ids`` (one transaction); return those that moved."""
        ended: list[uuid.UUID] = []
        async with self._postgres.session() as session:
            for job_id in job_ids:
                job = await self._reaper.terminate(
                    session,
                    job_id,
                    job_status=job_status,
                    doc_status=doc_status,
                    reason=reason,
                    error_type=error_type,
                    from_statuses=(JobStatus.WAITING,),
                )
                if job is not None:
                    ended.append(job_id)
        return ended


__all__ = ["JobWaitFacade", "WAIT_EXPIRED"]
