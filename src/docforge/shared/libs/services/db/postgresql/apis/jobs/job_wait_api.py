# ====== Code Summary ======
# JobWaitApi — the WAITING state of an ingest job: park a running job until a provider quota (or an
# allowed time window) opens again, and the three reads the quota resumer needs (the waits that are
# due, the waits past their ceiling, the waits whose cancel was requested). Parking is a DB-level
# conditional UPDATE from RUNNING with RETURNING, like every other job transition, so it never
# overwrites a cancel or a reap that committed first, and it never parks a job asked to stop. The
# resume itself is the ordinary claim (``JobLifecycleApi.mark_running`` admits a WAITING row with no
# cancel requested); a wait that lasted too long, or was cancelled, ends through the shared terminate.

# ====== Standard Library Imports ======
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

# ====== Third-Party Library Imports ======
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

# ====== Local Project Imports ======
from ...tables import Document, DocumentStatus, Job, JobKind, JobStageEvent, JobStatus


@dataclass(frozen=True, slots=True)
class WaitingJob:
    """
    A WAITING ingest job that is due: what the resumer needs to queue it again.

    Attributes:
        job_id (uuid.UUID): The job row.
        document_id (uuid.UUID): Its document (the ingest task's first argument).
        wait_count (int): How many times the job waited (part of its resume task id).
        force (bool): The run's ``force`` task argument, replayed by the resume task.
        correlation_id (str | None): The run's correlation id, replayed by the resume task.
    """

    job_id: uuid.UUID
    document_id: uuid.UUID
    wait_count: int
    force: bool = False
    correlation_id: str | None = None


class JobWaitApi:
    """Static data-access API: park an ingest job (WAITING) and list the waits to resume or expire."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("JobWaitApi is a static-only class and cannot be instantiated.")

    @staticmethod
    async def mark_waiting(
        session: AsyncSession,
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
        Park a RUNNING ingest job until ``resume_at`` (RUNNING → WAITING); report the wait number.

        A DB-level CONDITIONAL UPDATE (``WHERE id = :id AND status = 'running' AND kind = 'ingest'
        AND NOT cancel_requested`` with ``RETURNING``): a cancel or a reap that committed first
        leaves it a no-op (None), so the worker never parks a job someone else ended, nor one whose
        cooperative cancel was requested (the worker honours that cancel instead). On a winning transition, in the same
        transaction: the job's open stage-event row is closed as ``waiting`` (the next run opens its
        own), and the document follows PROCESSING → WAITING. The worker id is cleared: no worker
        holds a parked job.

        Args:
            session (AsyncSession): The active DB session.
            job_id (uuid.UUID): The job to park.
            reason (str): The fixed reason code of the wait (never a provider message).
            resume_at (datetime): When the job is due again (timezone-aware).
            now (datetime): The current time: the start of the wait when it is the job's first.
            scope (dict[str, Any] | None): What the wait is about (codes and names only).
            stage (str | None): The stage the job stopped in.
            stalled (int): The quota waits in a row without a new kept paid output, this one
                included (``job.wait_stalled``).

        Returns:
            int | None: The job's wait number (1 for its first wait) when this call parked it; None
                when the job is unknown, not an ingest job, no longer RUNNING, or asked to stop.
        """
        # 1. Conditional transition on committed data (only a still-running ingest job is parked).
        result = await session.execute(
            update(Job)
            .where(
                Job.id == job_id,
                Job.status == JobStatus.RUNNING,
                Job.kind == JobKind.INGEST,
                Job.cancel_requested.is_(False),
            )
            .values(
                status=JobStatus.WAITING,
                worker_id=None,
                wait_reason=reason,
                wait_resume_at=resume_at,
                wait_since=func.coalesce(Job.wait_since, now),
                wait_count=Job.wait_count + 1,
                wait_scope=scope,
                wait_stage=stage,
                wait_stalled=stalled,
            )
            .returning(Job.document_id, Job.wait_count)
        )
        row = result.first()
        if row is None:
            return None
        # 2. Close the stage row the job stopped in, then mirror the wait onto the document.
        await session.execute(
            update(JobStageEvent)
            .where(JobStageEvent.job_id == job_id, JobStageEvent.finished_at.is_(None))
            .values(status=JobStatus.WAITING.value, finished_at=now, detail=reason)
        )
        if row.document_id is not None:
            await session.execute(
                update(Document)
                .where(
                    Document.id == row.document_id,
                    Document.status == DocumentStatus.PROCESSING,
                )
                .values(status=DocumentStatus.WAITING)
            )
        return int(row.wait_count)

    @staticmethod
    async def list_due_waiting(
        session: AsyncSession, due_before: datetime, limit: int
    ) -> list[WaitingJob]:
        """
        The WAITING ingest jobs due at or before ``due_before`` (no cancel requested), oldest first.

        Args:
            session (AsyncSession): The active DB session.
            due_before (datetime): The latest resume time listed.
            limit (int): At most this many rows (bounded work; the next tick takes the rest).

        Returns:
            list[WaitingJob]: The due jobs.
        """
        result = await session.execute(
            select(Job.id, Job.document_id, Job.wait_count, Job.force, Job.correlation_id)
            .where(
                Job.status == JobStatus.WAITING,
                Job.kind == JobKind.INGEST,
                Job.cancel_requested.is_(False),
                Job.document_id.is_not(None),
                Job.wait_resume_at <= due_before,
            )
            .order_by(Job.wait_resume_at.asc(), Job.id.asc())
            .limit(limit)
        )
        return [
            WaitingJob(
                job_id=row.id,
                document_id=row.document_id,
                wait_count=int(row.wait_count),
                force=bool(row.force),
                correlation_id=row.correlation_id,
            )
            for row in result.all()
        ]

    @staticmethod
    async def list_wait_expired(
        session: AsyncSession, waiting_since_before: datetime, limit: int
    ) -> list[uuid.UUID]:
        """
        The WAITING jobs whose first wait started before ``waiting_since_before``, oldest first.

        Args:
            session (AsyncSession): The active DB session.
            waiting_since_before (datetime): The wait-ceiling cutoff (now minus the longest wait).
            limit (int): At most this many ids.

        Returns:
            list[uuid.UUID]: The ids of the jobs past their wait ceiling.
        """
        result = await session.execute(
            select(Job.id)
            .where(Job.status == JobStatus.WAITING, Job.wait_since < waiting_since_before)
            .order_by(Job.wait_since.asc(), Job.id.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    @staticmethod
    async def list_waiting_cancel_requested(session: AsyncSession, limit: int) -> list[uuid.UUID]:
        """
        The WAITING jobs whose cooperative cancel was requested (raised after they parked).

        No worker holds them to honour the flag and the claim refuses them, so the resumer ends them.

        Args:
            session (AsyncSession): The active DB session.
            limit (int): At most this many ids.

        Returns:
            list[uuid.UUID]: The ids, oldest first.
        """
        result = await session.execute(
            select(Job.id)
            .where(Job.status == JobStatus.WAITING, Job.cancel_requested.is_(True))
            .order_by(Job.created_at.asc(), Job.id.asc())
            .limit(limit)
        )
        return list(result.scalars().all())


__all__ = ["JobWaitApi", "WaitingJob"]
