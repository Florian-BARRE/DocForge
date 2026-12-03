# ====== Code Summary ======
# JobWaitFacade — the WAITING state of an ingest job, each call in its own transaction. The worker
# parks a running job whose provider quota is exhausted (``mark_waiting``); the quota resumer, in the
# reaper's cron, lists the parked jobs that are due (``list_due``) and fails the ones that waited past
# the ceiling (``expire``: job FAILED ``provider_quota_wait_expired``, its document FAILED, through
# the shared terminate restricted to a still-WAITING row). The resume itself is the ordinary claim
# (``JobsFacade.mark_running`` admits WAITING). Pure Postgres, via JobApi.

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
# The fixed message recorded on it: it names no provider, URL or key.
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
        failed: list[uuid.UUID] = []
        async with self._postgres.session() as session:
            for job_id in await JobApi.list_wait_expired(session, waiting_since_before, limit):
                job = await self._reaper.terminate(
                    session,
                    job_id,
                    job_status=JobStatus.FAILED,
                    doc_status=DocumentStatus.FAILED,
                    reason=_WAIT_EXPIRED_REASON,
                    error_type=WAIT_EXPIRED,
                    from_statuses=(JobStatus.WAITING,),
                )
                if job is not None:
                    failed.append(job_id)
        if failed:
            self.logger.warning(f"Failed {len(failed)} job(s) past the longest wait: {failed}")
        return failed


__all__ = ["JobWaitFacade", "WAIT_EXPIRED"]
