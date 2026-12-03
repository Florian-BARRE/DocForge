# ====== Code Summary ======
# RowRestorer — writes a bundle's rows through the transfer facade: the blobs (content-verified bytes
# STREAMED to S3 in a bounded byte-budget batch, the key pinned to the content hash), one table file in
# one transaction (every row deserialized and id-remapped), and the metadata rows (owner id remapped,
# field_name resolved to the new field id, unknown fields dropped).

# ====== Standard Library Imports ======
from __future__ import annotations

from collections.abc import Callable
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import CollectionTransferFacade
from shared_libs.services.db.postgresql.tables import Blob
from shared_libs.services.db.s3 import S3Object

# ====== Local Project Imports ======
from ..bundle import BundleReader
from ..paths import BundlePaths
from .remap import RemapContext
from .rows import RowDeserializer


class RowRestorer:
    """Restores the bundle's blobs, table files and metadata rows through the transfer facade."""

    logger = loggerplusplus.bind(identifier="RowRestorer")

    def __init__(
        self, facade: CollectionTransferFacade, reader: BundleReader, *, blob_batch_bytes: int
    ) -> None:
        """
        Args:
            facade (CollectionTransferFacade): The store gateway (id-remapped restore writes).
            reader (BundleReader): The validated bundle reader.
            blob_batch_bytes (int): Byte budget of one blob flush (bounds peak resident memory).
        """
        self._facade = facade
        self._reader = reader
        self._blob_batch_bytes = blob_batch_bytes

    async def blobs(self) -> int:
        """Register the blob rows + upload their content-verified bytes, STREAMED in bounded batches.

        The bundle can carry up to IMPORT_MAX_BUNDLE_BYTES of blob bytes; reading them all into memory
        before a single store would make the whole bundle resident at once. Instead this accumulates
        blob bytes only up to ``_blob_batch_bytes`` (one blob always fits, however large), flushes that
        batch to S3 + the registry, releases it, and continues — so peak resident memory is bounded by
        one batch, mirroring the exporter's one-blob-at-a-time streaming. Each ``store_blobs`` is
        idempotent (dedup by content hash) and a partial-then-failed import is cleaned by the rollback.

        Returns:
            int: How many blob registry rows were restored (for the manifest reconciliation).
        """
        objects: list[S3Object] = []
        rows: list[Blob] = []
        pending_bytes = 0
        restored = 0
        for data in self._reader.iter_rows(BundlePaths.BLOBS):
            blob = RowDeserializer.blob(data)

            # Content-addressing invariant: a blob's storage key IS its content hash (see the upload
            # and cache paths). NEVER trust the bundle's own s3_key — a tampered bundle can set it to
            # a VICTIM object's key while carrying attacker bytes, and read_blob only verifies the
            # content_hash, not the key, so the put would overwrite that victim object. Pin both the
            # uploaded object key and the registered row to the content hash: an import can then only
            # ever write to its own content address. A legitimate bundle already has them equal.
            if blob.s3_key != blob.content_hash:
                self.logger.warning(
                    f"Bundle blob s3_key '{blob.s3_key}' != content_hash '{blob.content_hash}' — "
                    f"pinning to the content hash (content-addressing invariant)."
                )
                blob.s3_key = blob.content_hash

            content = self._reader.read_blob(blob.content_hash)
            rows.append(blob)
            objects.append(
                S3Object(key=blob.content_hash, data=content, content_type=blob.mime_type)
            )
            pending_bytes += len(content)
            restored += 1

            # Flush once the byte budget is reached, then release the batch so it can be reclaimed.
            if pending_bytes >= self._blob_batch_bytes:
                await self._facade.store_blobs(objects, rows)
                objects, rows, pending_bytes = [], [], 0

        if objects:
            await self._facade.store_blobs(objects, rows)
        return restored

    async def table(
        self, path: str, ctx: RemapContext, deserialize: Callable[[dict, RemapContext], Any]
    ) -> int:
        """Stream one table file, deserialize+remap every row, insert it in ONE tx; return the count."""
        rows = [deserialize(data, ctx) for data in self._reader.iter_rows(path)]
        await self._facade.restore_rows(rows)
        return len(rows)

    async def metadata(self, path: str, ctx: RemapContext, *, chunk_scope: bool) -> None:
        """Restore metadata rows, remapping the owner id + field_name → new field id (dropping unknown)."""
        rows = []
        for data in self._reader.iter_rows(path):
            row = (
                RowDeserializer.chunk_metadata(data, ctx)
                if chunk_scope
                else RowDeserializer.document_metadata(data, ctx)
            )
            if row is not None:
                rows.append(row)
        await self._facade.restore_rows(rows)


__all__ = ["RowRestorer"]
