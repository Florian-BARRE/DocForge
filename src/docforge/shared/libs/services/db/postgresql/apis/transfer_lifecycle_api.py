# ====== Code Summary ======
# TransferLifecycleApi — the CONDITIONAL lifecycle writes of a `collection_transfer` row, and the
# activity probe the reaper runs before it deletes a half-imported collection. Every transition is one
# ``UPDATE ... WHERE id = :id AND status IN (:from) RETURNING id``, never a load-then-mutate: an arq
# re-delivery, the worker's terminal write and the reaper can race on the same row, and Postgres
# re-evaluates the WHERE on the committed row, so exactly one of them wins and the others learn it
# (False) instead of overwriting a committed DONE or FAILED. The reap is one statement for the same
# reason: two reapers never both claim a row, and a row marked DONE in the meantime is not reaped.
# Postgres-only, session-driven; the TransferTrackerFacade composes it.

# ====== Standard Library Imports ======
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

# ====== Third-Party Library Imports ======
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

# ====== Internal Project Imports ======
from ..tables import AuditLog, CollectionTransfer, ConfigVersion, Job, TransferStatus

# An audited request below this status changed something (a 4xx/5xx wrote nothing).
_FIRST_FAILED_STATUS = 400


class TransferLifecycleApi:
    """Static conditional transitions of the collection-transfer row, plus the orphan activity probe."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("TransferLifecycleApi is a static-only class and cannot be instantiated.")

    @staticmethod
    async def transition(
        session: AsyncSession,
        transfer_id: uuid.UUID,
        allowed: Sequence[TransferStatus],
        **values: Any,
    ) -> bool:
        """
        Write ``values`` on the row only while its status is one of ``allowed``.

        Args:
            session (AsyncSession): The active DB session.
            transfer_id (uuid.UUID): The transfer row.
            allowed (Sequence[TransferStatus]): The statuses the row may be in for the write to apply.
            **values (Any): The columns to set (``updated_at`` is bumped by the column's onupdate).

        Returns:
            bool: True when this call wrote the row; False when it is unknown or in another status.
        """
        result = await session.execute(
            update(CollectionTransfer)
            .where(CollectionTransfer.id == transfer_id, CollectionTransfer.status.in_(allowed))
            .values(**values)
            .returning(CollectionTransfer.id)
        )
        return result.first() is not None

    @staticmethod
    async def reap_stale(
        session: AsyncSession, older_than_seconds: float, error: str, finished_at: datetime
    ) -> list[Row[Any]]:
        """
        Fail, in ONE statement, every RUNNING transfer untouched past the staleness horizon.

        ``updated_at`` is the only liveness signal (no heartbeat); the caller's horizon exceeds arq's
        hard job timeout, so a matching row is orphaned, never a healthy run. A row the worker marked
        DONE or FAILED first no longer matches, and a concurrent reaper finds nothing left to claim.

        Args:
            session (AsyncSession): The active DB session.
            older_than_seconds (float): The staleness horizon.
            error (str): The failure message stamped on each reaped row.
            finished_at (datetime): The terminal timestamp stamped on each reaped row.

        Returns:
            list[Row]: ``(id, kind, collection_id, started_at)`` of each reaped row, oldest first.
        """
        result = await session.execute(
            update(CollectionTransfer)
            .where(
                CollectionTransfer.status == TransferStatus.RUNNING,
                CollectionTransfer.updated_at < func.now() - timedelta(seconds=older_than_seconds),
            )
            .values(status=TransferStatus.FAILED, error=error, finished_at=finished_at)
            .returning(
                CollectionTransfer.id,
                CollectionTransfer.kind,
                CollectionTransfer.collection_id,
                CollectionTransfer.started_at,
            )
        )
        return sorted(result.all(), key=lambda row: (row.started_at is None, row.started_at))

    @staticmethod
    async def collection_written_since(
        session: AsyncSession, collection_id: uuid.UUID, since: datetime | None
    ) -> bool:
        """
        Whether anyone wrote to a collection outside the import that created it.

        An import restores rows straight through the store: it creates no ingestion job, no config
        version beyond the creation one, and no audited request on the collection. Any of those is
        therefore someone else's write: an upload or reingest (a job), a config change (a version),
        or any successful mutating API call on it since the import was claimed (the audit trail).

        Args:
            session (AsyncSession): The active DB session.
            collection_id (uuid.UUID): The collection the import created.
            since (datetime | None): When the import was claimed (None: any audited write counts).

        Returns:
            bool: True when at least one such write exists.
        """
        audited = select(AuditLog.id).where(
            AuditLog.target_type == "collection",
            AuditLog.target_id == str(collection_id),
            AuditLog.status_code < _FIRST_FAILED_STATUS,
        )
        if since is not None:
            audited = audited.where(AuditLog.created_at >= since)
        result = await session.execute(
            select(
                or_(
                    exists(select(Job.id).where(Job.collection_id == collection_id)),
                    exists(
                        select(ConfigVersion.id).where(
                            ConfigVersion.collection_id == collection_id, ConfigVersion.version > 1
                        )
                    ),
                    exists(audited),
                )
            )
        )
        return bool(result.scalar())


__all__ = ["TransferLifecycleApi"]
