# ====== Code Summary ======
# TransferTrackerFacade — the lifecycle of a `collection_transfer` tracking row: the router creates
# it PENDING and enqueues the worker task with its id; the worker task drives it RUNNING → DONE /
# FAILED, streaming progress and (for export) stamping the bundle artifact reference the download
# endpoint later reads. Distinct from CollectionTransferFacade (which moves the actual data): this
# façade only touches the one tracking row, so the status surface and the heavy engine stay decoupled.
# Every transition is CONDITIONAL on the row's status (TransferLifecycleApi) and reports whether it
# took: only a PENDING row is claimed (an arq re-delivery of a finished or running transfer does
# nothing), only a RUNNING row is finished, and the reaper fails stale RUNNING rows in one statement,
# so the worker, a re-delivery and the reaper can never overwrite each other's committed outcome. An
# IMPORT records its new collection's id as soon as the collection exists (``attach_collection``), so
# a reaped import names the incomplete collection it left: nothing is deleted, the row says it was
# kept, and the user decides.

# ====== Standard Library Imports ======
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# ====== Internal Project Imports ======
from loggerplusplus import LoggerClass

from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.apis import TransferApi, TransferLifecycleApi
from shared_libs.services.db.postgresql.tables import (
    CollectionTransfer,
    TransferKind,
    TransferStatus,
)

_RUNNING = (TransferStatus.RUNNING,)
# The message of an import that did not finish and left its collection behind (never deleted for
# the user: it is tagged ``incomplete-import``, its id is on the transfer, and the user decides).
KEPT_COLLECTION_NOTE = (
    "the incomplete collection it created was kept (tagged 'incomplete-import') — check it, and "
    "delete it if it is not wanted"
)
KEPT_COLLECTION_MESSAGE = f"import did not finish (its worker stopped); {KEPT_COLLECTION_NOTE}"
# A failure may close a transfer that never started (PENDING) or one in flight, never a terminal one.
_OPEN = (TransferStatus.PENDING, TransferStatus.RUNNING)


@dataclass(frozen=True, slots=True)
class ReapedTransfer:
    """A transfer the reaper failed, and the incomplete collection an import left (None if none)."""

    transfer_id: uuid.UUID
    incomplete_collection_id: uuid.UUID | None


class TransferTrackerFacade(LoggerClass):
    """Create + drive a collection-transfer tracking row through its lifecycle."""

    def __init__(self, postgres: PostgresClient) -> None:
        LoggerClass.__init__(self)
        self._postgres = postgres

    async def create(
        self,
        kind: TransferKind,
        *,
        collection_id: uuid.UUID | None = None,
        collection_name: str | None = None,
        s3_key: str | None = None,
        expires_at: datetime | None = None,
    ) -> CollectionTransfer:
        """
        Insert a PENDING transfer row (the router does this before enqueue) and return it.

        ``expires_at`` is stamped at admission for an IMPORT (its staged bundle's reclaim horizon, so
        a failed/abandoned import is swept by the transfer GC like an expired export); an EXPORT stamps
        it later, at ``set_artifact``, once its bundle exists.
        """
        row = CollectionTransfer(
            kind=kind,
            status=TransferStatus.PENDING,
            collection_id=collection_id,
            collection_name=collection_name,
            s3_key=s3_key,
            expires_at=expires_at,
        )
        async with self._postgres.session() as session:
            return await TransferApi.create(session, row)

    async def get(self, transfer_id: uuid.UUID) -> CollectionTransfer | None:
        """Fetch a transfer row by id."""
        async with self._postgres.session() as session:
            return await TransferApi.get(session, transfer_id)

    async def _transition(
        self, transfer_id: uuid.UUID, allowed: tuple[TransferStatus, ...], **values: Any
    ) -> bool:
        """Apply one conditional write (see TransferLifecycleApi.transition); True when it took."""
        async with self._postgres.session() as session:
            return await TransferLifecycleApi.transition(session, transfer_id, allowed, **values)

    async def mark_running(self, transfer_id: uuid.UUID, started_at: datetime) -> bool:
        """Claim a PENDING row for the worker (→ RUNNING).

        Returns:
            bool: False when the row is not PENDING (already running, done, failed or reaped — an
            arq re-delivery): the caller must not run the transfer.
        """
        return await self._transition(
            transfer_id,
            (TransferStatus.PENDING,),
            status=TransferStatus.RUNNING,
            started_at=started_at,
        )

    async def report_progress(self, transfer_id: uuid.UUID, stage: str, progress: int) -> None:
        """Record the current stage + coarse percentage of a RUNNING row (best-effort live progress)."""
        await self._transition(transfer_id, _RUNNING, stage=stage, progress=progress)

    async def attach_collection(self, transfer_id: uuid.UUID, collection_id: uuid.UUID) -> bool:
        """Record a RUNNING IMPORT's new collection the moment it exists (before the restore fills it).

        The id is not served while the import is in flight (see the transfers router): it only lets
        the reaper roll back the collection of an import killed mid-restore.

        Returns:
            bool: False when the row is no longer RUNNING (reaped meanwhile): the import must stop.
        """
        return await self._transition(transfer_id, _RUNNING, collection_id=collection_id)

    async def set_artifact(
        self,
        transfer_id: uuid.UUID,
        *,
        s3_key: str,
        size_bytes: int,
        format_version: int,
        dense_dim: int,
        counts: dict[str, Any],
        expires_at: datetime | None = None,
    ) -> bool:
        """Stamp a RUNNING export's bundle reference (the download endpoint reads this).

        Returns:
            bool: False when the row is no longer RUNNING (reaped meanwhile).
        """
        return await self._transition(
            transfer_id,
            _RUNNING,
            s3_key=s3_key,
            size_bytes=size_bytes,
            format_version=format_version,
            dense_dim=dense_dim,
            counts=counts,
            expires_at=expires_at,
        )

    async def mark_done(
        self,
        transfer_id: uuid.UUID,
        finished_at: datetime,
        *,
        collection_id: uuid.UUID | None = None,
        collection_name: str | None = None,
        counts: dict[str, Any] | None = None,
    ) -> bool:
        """Terminal success of a RUNNING row — 100%, DONE, and (for import) the new collection.

        Returns:
            bool: False when the row is no longer RUNNING (reaped meanwhile): the caller must undo
            what it produced instead of reporting success.
        """
        values: dict[str, Any] = {
            "status": TransferStatus.DONE,
            "progress": 100,
            "finished_at": finished_at,
        }
        for key, value in (
            ("collection_id", collection_id),
            ("collection_name", collection_name),
            ("counts", counts),
        ):
            if value is not None:
                values[key] = value
        return await self._transition(transfer_id, _RUNNING, **values)

    async def mark_failed(
        self,
        transfer_id: uuid.UUID,
        error: str,
        finished_at: datetime,
        *,
        collection_kept: bool = False,
    ) -> bool:
        """Terminal failure of a PENDING or RUNNING row — FAILED with the error in clear.

        ``collection_kept`` adds that the import left its (incomplete) collection behind, kept for
        the user to check or delete.

        Returns:
            bool: False when the row was already terminal (DONE, FAILED or reaped): nothing changed.
        """
        message = f"{error}; {KEPT_COLLECTION_NOTE}" if collection_kept else error
        return await self._transition(
            transfer_id, _OPEN, status=TransferStatus.FAILED, error=message, finished_at=finished_at
        )

    async def mark_collection_kept(self, transfer_id: uuid.UUID) -> None:
        """Explain on a FAILED import that the incomplete collection it created was kept."""
        await self._transition(transfer_id, (TransferStatus.FAILED,), error=KEPT_COLLECTION_MESSAGE)

    async def reap_stale(self, older_than_seconds: float) -> list[ReapedTransfer]:
        """
        Fail every RUNNING transfer whose progress froze past the staleness horizon — orphan recovery.

        A worker hard-killed (SIGKILL) mid-transfer never runs the task's handlers, so its row would
        stay RUNNING forever: the transfer GC never reclaims its staged bundle (GC only sweeps terminal,
        expired rows) and the UI shows an eternal spinner. This sweep fails each such row in ONE
        conditional statement, so a row the worker finished meanwhile is left alone and two reapers
        never claim the same row.

        An IMPORT killed mid-restore leaves an incomplete collection: the import records its id on the
        row as soon as it exists (``attach_collection``), so each reaped IMPORT that carries one is
        returned with it as ``incomplete_collection_id``. It is never deleted here: the caller states
        on the row that it was kept, and the user decides.

        Args:
            older_than_seconds (float): The staleness horizon; MUST exceed arq's hard job_timeout
                ceiling so a healthy long transfer is never reaped.

        Returns:
            list[ReapedTransfer]: The reaped transfers and their incomplete collections (empty when
            nothing was stale).
        """
        minutes = int(older_than_seconds // 60)
        error = (
            f"reaped: transfer stalled RUNNING for >{minutes}m beyond the reap horizon — "
            f"presumed orphaned by a worker crash/hard-kill (no transfer runs this long)"
        )
        async with self._postgres.session() as session:
            rows = await TransferLifecycleApi.reap_stale(
                session, older_than_seconds, error, datetime.now(UTC)
            )
        reaped = [
            ReapedTransfer(
                transfer_id=row.id,
                incomplete_collection_id=(
                    row.collection_id if row.kind == TransferKind.IMPORT else None
                ),
            )
            for row in rows
        ]
        if reaped:
            self.logger.warning(f"Reaped {len(reaped)} stuck transfer(s): {error}")
        return reaped


__all__ = [
    "KEPT_COLLECTION_MESSAGE",
    "KEPT_COLLECTION_NOTE",
    "ReapedTransfer",
    "TransferTrackerFacade",
]
