# ====== Code Summary ======
# DocumentDeleter — the coherent cross-store deletion of documents, one or a bounded-batch set:
# Qdrant points first (no orphan point search could still return), the Postgres cascade, the
# reference-filtered blob purge (re-checked inside the DELETE), S3 last — after the commit — then the
# best-effort reclaim of the documents' run trace payloads. DocumentsFacade delegates to it.

# ====== Standard Library Imports ======
import uuid
from collections.abc import Sequence

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.apis import ArtifactCacheApi, BlobApi, DocumentApi, JobApi
from shared_libs.services.db.qdrant import QdrantClient, QdrantIndexApi
from shared_libs.services.db.s3 import S3Client, S3ObjectApi

# ====== Local Project Imports ======
from .helpers import DatabaseHelpers
from .trace_purge import TracePurgeHelper

# The bulk-delete chunk size: each batch is one short transaction, so a 100k delete stays a stream
# of bounded units rather than a single long-held write lock. Tune with load, not correctness.
_DELETE_BATCH_SIZE = 500


class DocumentDeleter(LoggerClass):
    """Cross-store document deletion — Qdrant points, PG cascade, guarded blob purge, S3 last."""

    def __init__(self, postgres: PostgresClient, qdrant: QdrantClient, s3: S3Client) -> None:
        """
        Args:
            postgres (PostgresClient): The tabular truth (documents, cascade, blob registry, jobs).
            qdrant (QdrantClient): The derived vector index purged first.
            s3 (S3Client): The object store purged last (orphan blobs + trace payloads).
        """
        LoggerClass.__init__(self)
        self._postgres = postgres
        self._qdrant = qdrant
        self._s3 = s3

    async def delete(self, document_id: uuid.UUID) -> bool:
        """
        Delete a document everywhere — Qdrant points first, PG cascade, filtered blob purge.

        Returns:
            bool: Whether the document existed.
        """
        async with self._postgres.session() as session:
            # 1. Locate it (its collection names the Qdrant collection).
            document = await DocumentApi.get(session, document_id)
            if document is None:
                return False
            name = DatabaseHelpers.qdrant_collection_name(document.collection_id)
            # 2. Derived index first — no orphan points that search could still return.
            await QdrantIndexApi.delete_by_document(self._qdrant.raw, name, document_id)
            # 3. Gather purge candidates, cascade-delete, keep only true orphans. The document's job
            #    ids are captured BEFORE the cascade removes them — their trace payloads are purged
            #    from the object store after the commit (the DB rows cascade; only S3 needs it).
            trace_job_ids = await JobApi.list_job_ids_for_document(session, document_id)
            candidates = await BlobApi.collect_hashes_for_document(session, document_id)
            # Drop the document's stage-cache pointer rows too (its cached parse is now unreachable);
            # the orphaned S3 bytes are reclaimed by the cache GC's global orphan sweep.
            await ArtifactCacheApi.delete_for_documents(session, [document_id])
            await DocumentApi.delete(session, document_id)
            await session.flush()
            # Guarded purge: the reference test is re-evaluated INSIDE the DELETE (not at an earlier
            # SELECT), so a hash a concurrent ingest re-referenced between the flush and the commit is
            # kept — and only the rows actually removed come back for the S3 delete.
            orphans = await BlobApi.delete_unreferenced(session, candidates)
        # 4. S3 last, AFTER the commit — a failed S3 delete only leaves harmless orphan objects.
        if orphans:
            async with self._s3.client() as s3:
                await S3ObjectApi.delete_many(s3, self._s3.bucket, orphans)
        # 5. Reclaim the document's runs' full-trace payloads (best-effort — never fails the delete).
        await TracePurgeHelper.purge(self._postgres, self._s3, trace_job_ids)
        self.logger.info(f"Document {document_id} deleted ({len(orphans)} blobs purged)")
        return True

    async def delete_many(self, document_ids: Sequence[uuid.UUID]) -> int:
        """
        Delete a SET of documents everywhere, in bounded batches, in the single-delete's coherent order.

        Generalises ``delete`` for the 100k-scale bulk path WITHOUT a long single transaction: the
        target set is processed in bounded chunks (``_DELETE_BATCH_SIZE``), each chunk one short
        transaction that is fully set-based (no per-document round-trip) — Qdrant points first (one
        ``MatchAny`` per collection so the vectors are gone before any search could return them), then
        the Postgres cascade (``DELETE ... WHERE id IN``), then the reference-filtered blob purge (a
        blob still referenced by a surviving document — even one in a later batch — is kept), and S3
        last, after each chunk's commit, so a failed object delete only leaves harmless orphans. The
        whole matched set is always processed (no silent cap — unlike the reingest fan-out).

        Args:
            document_ids (Sequence[uuid.UUID]): The already-resolved, already-authorised targets.

        Returns:
            int: How many documents actually existed and were deleted.
        """
        # 1. De-duplicate while preserving order; nothing to do on an empty set.
        unique_ids = list(dict.fromkeys(document_ids))
        if not unique_ids:
            return 0

        # 2. Delete in bounded batches so transaction/lock/memory footprint stays flat at any scale.
        total_deleted = 0
        for start in range(0, len(unique_ids), _DELETE_BATCH_SIZE):
            batch = unique_ids[start : start + _DELETE_BATCH_SIZE]
            total_deleted += await self._delete_batch(batch)
        self.logger.info(
            f"Bulk-deleted {total_deleted} document(s) across {len(unique_ids)} target(s)"
        )
        return total_deleted

    async def _delete_batch(self, batch: Sequence[uuid.UUID]) -> int:
        """Delete one bounded batch coherently (Qdrant points → PG cascade → orphan-only S3 purge)."""
        async with self._postgres.session() as session:
            # 1. Resolve the LIVE targets in this batch and group them by their Qdrant collection.
            documents = await DocumentApi.get_by_ids(session, batch)
            if not documents:
                return 0
            live_ids = [document.id for document in documents]
            by_collection: dict[uuid.UUID, list[uuid.UUID]] = {}
            for document in documents:
                by_collection.setdefault(document.collection_id, []).append(document.id)

            # 2. Derived index first — purge every collection's points before the PG cascade.
            for collection_id, ids in by_collection.items():
                name = DatabaseHelpers.qdrant_collection_name(collection_id)
                await QdrantIndexApi.delete_by_documents(self._qdrant.raw, name, ids)

            # 3. Candidates (batched), set-based cascade delete, then keep only true orphans. Capture
            #    the batch's job ids BEFORE the cascade so their trace payloads can be reclaimed after.
            trace_job_ids = await JobApi.list_job_ids_for_documents(session, live_ids)
            candidates = await BlobApi.collect_hashes_for_documents(session, live_ids)
            # Drop the batch's stage-cache pointer rows; the cache GC sweeps the orphaned S3 bytes.
            await ArtifactCacheApi.delete_for_documents(session, live_ids)
            deleted = await DocumentApi.delete_many(session, live_ids)
            await session.flush()
            # Guarded purge (see ``delete``): the reference re-check lives in the DELETE, so a
            # concurrently-ingested hash is never stranded; RETURNING gives the exact S3 delete set.
            orphans = await BlobApi.delete_unreferenced(session, candidates)

        # 4. S3 last, AFTER the commit — a failed object delete only leaves harmless orphans.
        if orphans:
            async with self._s3.client() as s3:
                await S3ObjectApi.delete_many(s3, self._s3.bucket, orphans)
        # 5. Reclaim the batch's runs' full-trace payloads (best-effort — never fails the delete).
        await TracePurgeHelper.purge(self._postgres, self._s3, trace_job_ids)
        return deleted


__all__ = ["DocumentDeleter"]
