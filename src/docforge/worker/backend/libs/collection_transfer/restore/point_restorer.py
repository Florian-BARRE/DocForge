# ====== Code Summary ======
# PointRestorer — restores a bundle's Qdrant points under their REMAPPED ids, in bounded upsert
# batches. Every metadata sparse vector (meta_*_bm25) is dropped from the bundle points and re-encoded
# through the imported collection's sparse provider once all points are in; the content sparse vector
# is re-encoded per batch when the bundle cannot vouch for its encoder (ImportContentSparse). Both
# re-encodes are best-effort: they never fail an import already written.

# ====== Standard Library Imports ======
from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.build.validation_message import ValidationMessage
from shared_libs.services.db.facades import CollectionTransferFacade
from shared_libs.services.db.qdrant import QdrantPoint, VectorNames

# ====== Local Project Imports ======
from ..bundle import BundleReader
from ..paths import BundlePaths
from .content_sparse import ImportContentSparse
from .remap import RemapContext

# Rebuilds one bundle point record under the remapped ids (None: an orphan point, skipped).
PointMapper = Callable[[dict[str, Any], RemapContext], QdrantPoint | None]


class PointRestorer:
    """Upserts the bundle's points in batches, then re-encodes the vectors it could not copy."""

    logger = loggerplusplus.bind(identifier="PointRestorer")

    def __init__(
        self,
        facade: CollectionTransferFacade,
        reader: BundleReader,
        *,
        point_batch: int,
        to_point: PointMapper,
    ) -> None:
        """
        Args:
            facade (CollectionTransferFacade): The store gateway (vector space, upserts, re-encode).
            reader (BundleReader): The validated bundle reader.
            point_batch (int): How many points to accumulate before an upsert (bounds memory).
            to_point (PointMapper): Rebuilds one point record under the remapped ids.
        """
        self._facade = facade
        self._reader = reader
        self._point_batch = point_batch
        self._to_point = to_point

    async def restore(
        self,
        collection_id: uuid.UUID,
        ctx: RemapContext,
        dense_dim: int,
        *,
        content_sparse_needed: bool,
    ) -> int:
        """Ensure the vector space and upsert every point under its REMAPPED id; return the count.

        Every metadata sparse vector (``meta_*_bm25``) is DROPPED from the bundle points and
        re-encoded through the imported collection's configured sparse provider once all points are
        in: a bundle from an older engine may carry them in another encoding (e.g. local BM25 under a
        bge_server sparse config), and copying them would mix encoders. Content and dense vectors
        travel as they are — except the content sparse vector when the bundle cannot vouch for its
        encoder (``ImportContentSparse``): it is re-encoded from the chunk text per batch. Both
        re-encodes are best-effort (a down sparse provider leaves the meta vectors absent, repairable
        with the meta-vector backfill, and keeps the bundle's content vectors with needs_reindex
        raised) — they never fail an import already written.
        """
        content_sparse = ImportContentSparse(self._facade, collection_id)
        batch: list[QdrantPoint] = []
        ensured = False
        dropped = False
        restored = 0
        for record in self._reader.iter_rows(BundlePaths.POINTS):
            point = self._to_point(record, ctx)
            if point is None:
                continue
            if not ensured:
                await self._facade.ensure_vector_space(collection_id, dense_dim)
                if content_sparse_needed:
                    await content_sparse.prepare()
                ensured = True
            for vector in [name for name in point.sparse if VectorNames.is_field_sparse(name)]:
                point.sparse.pop(vector)
                dropped = True
            batch.append(point)
            restored += 1
            if len(batch) >= self._point_batch:
                await content_sparse.apply(batch)
                await self._facade.upsert_points(collection_id, batch)
                batch = []
        if batch:
            await content_sparse.apply(batch)
            await self._facade.upsert_points(collection_id, batch)
        await content_sparse.finish()
        if dropped:
            await self.__reencode_meta_lexical(collection_id)
        return restored

    async def __reencode_meta_lexical(self, collection_id: uuid.UUID) -> None:
        """Re-encode the metadata lexical vectors through the sparse provider (best-effort)."""
        try:
            documents, points = await self._facade.reencode_meta_lexical_vectors(collection_id)
            self.logger.info(
                f"Re-encoded the metadata lexical vectors on {points} point(s) of {documents} "
                f"document(s) through the configured sparse provider (bundle copies dropped)"
            )
        except Exception as exc:  # noqa: BLE001 — the import is written; this is a repairable gap.
            self.logger.warning(
                f"Metadata lexical re-encode failed after import of {collection_id} "
                f"({ValidationMessage.describe(exc)}) — run "
                f"the meta-vector backfill once the sparse provider is reachable"
            )


__all__ = ["PointMapper", "PointRestorer"]
