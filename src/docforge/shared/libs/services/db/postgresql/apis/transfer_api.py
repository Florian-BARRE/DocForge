# ====== Code Summary ======
# TransferApi — the data-access API for the `collection_transfer` tracking row: create the record,
# fetch it, list the expired ones the GC reclaims, and delete one. The lifecycle writes (claim,
# progress, done, failed, reap) are conditional on the row's status and live in TransferLifecycleApi.
# Postgres-only, session-driven — the façade composes it.

# ====== Standard Library Imports ======
import uuid
from datetime import datetime

# ====== Third-Party Library Imports ======
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# ====== Internal Project Imports ======
from ..tables import CollectionTransfer


class TransferApi:
    """Static data-access API for the collection-transfer tracking row."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("TransferApi is a static-only class and cannot be instantiated.")

    @staticmethod
    async def create(session: AsyncSession, transfer: CollectionTransfer) -> CollectionTransfer:
        """Insert a transfer row and return it (flushed, so its id is populated)."""
        session.add(transfer)
        await session.flush()
        return transfer

    @staticmethod
    async def get(session: AsyncSession, transfer_id: uuid.UUID) -> CollectionTransfer | None:
        """Fetch a transfer row by id, or None."""
        return await session.get(CollectionTransfer, transfer_id)

    @staticmethod
    async def list_expired(session: AsyncSession, now: datetime) -> list[CollectionTransfer]:
        """Return every transfer whose S3 object has expired and is still reclaimable — both kinds.

        Two kinds of object leak here: an EXPORT's produced bundle and an IMPORT's STAGED bundle. Both
        carry an ``s3_key`` and get an ``expires_at`` stamp (export: at ``set_artifact``; import: at
        admission); ``expires_at`` NULL means keep-forever (skipped), and a row with no ``s3_key`` has
        nothing to delete. The GC caller drops the S3 object + the row. ``kind`` is NOT filtered — the
        sweep is kind-agnostic so a failed/abandoned import is reclaimed exactly like an expired export.
        """
        result = await session.execute(
            select(CollectionTransfer).where(
                CollectionTransfer.s3_key.is_not(None),
                CollectionTransfer.expires_at.is_not(None),
                CollectionTransfer.expires_at < now,
            )
        )
        return list(result.scalars().all())

    @staticmethod
    async def delete(session: AsyncSession, transfer_id: uuid.UUID) -> None:
        """Delete a transfer tracking row (its bundle bytes are the caller's to reclaim first)."""
        row = await session.get(CollectionTransfer, transfer_id)
        if row is not None:
            await session.delete(row)


__all__ = ["TransferApi"]
