# ====== Code Summary ======
# CollectionImporterV1 — the "translator in reverse" for a v1 bundle: it creates a BRAND-NEW
# collection (fresh UUID; the name is renamed on collision, never an overwrite), builds a RemapContext
# (fresh ids for every entity), then STAGES the restore in FK order — blobs first (documents/pages/
# figures reference them), then the catalogue, metadata (field id remapped by name), pages, the IR,
# the chunks, and finally the Qdrant vectors (a target metadata vector declared in the local BM25
# encoding never takes the bundle's copy — it is re-encoded locally after the upsert, so an old-bundle
# BGE sparse vector never mixes into an IDF space). Blob bytes are STREAMED in a bounded byte-budget batch
# (never the whole bundle resident at once), mirroring the exporter's one-blob-at-a-time shape. Every
# id is REGENERATED and every foreign key rewritten
# consistently, so a bundle restores anywhere — including back onto its origin server (id preservation
# would collide on the global primary keys). The chunk's new UUID is reused as its Qdrant point id, so
# chunk.id == point.id still holds. An in-process failure (an ``Exception``) ROLLS BACK the new
# collection (Qdrant drop → PG cascade → orphan-only blob purge), as the importer always did. An
# interruption (cancellation, arq timeout, hard kill) deletes nothing: the collection is created tagged
# INCOMPLETE_IMPORT_TAG and its id reported at once (``on_created``), for the user to decide. Masked
# provider secrets are imported blank and named in the result for re-entry (ImportedSecrets). The
# row and blob writes live in RowRestorer, the point upserts in PointRestorer, and the importer
# registry keyed on format_version (importer_registry.py) is the seam a future V2 migrator slots into.

# ====== Standard Library Imports ======
from __future__ import annotations

import uuid
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.build.validation_message import ValidationMessage
from shared_libs.pipelines.ingest import BlobNormalizationError, BlobNormalizer
from shared_libs.pipelines.validation import BlobStructureValidator, BlobValidationError
from shared_libs.public_models import FieldScope
from shared_libs.services.db.facades import CollectionTransferFacade
from shared_libs.services.db.postgresql.tables import Collection, MetadataField
from shared_libs.services.db.qdrant import QdrantPoint, SparseVec

# ====== Local Project Imports ======
from ..bundle import BundleReader
from ..manifest import CollectionContractModel, TransferCounts
from ..paths import BundlePaths
from .content_sparse import ImportContentSparse
from .import_result import (
    INCOMPLETE_IMPORT_TAG,
    CollectionImportError,
    CreatedFn,
    ImportResult,
    ProgressFn,
)
from .imported_secrets import ImportedSecrets
from .point_restorer import PointRestorer
from .remap import RemapBuilder, RemapContext
from .row_restorer import RowRestorer
from .rows import RowDeserializer


class CollectionImporterV1:
    """Restores a v1 `.dcexport` bundle as a NEW collection (id-remapped, transactional rollback)."""

    logger = loggerplusplus.bind(identifier="CollectionImporterV1")

    def __init__(
        self,
        facade: CollectionTransferFacade,
        reader: BundleReader,
        *,
        progress: ProgressFn | None = None,
        on_created: CreatedFn | None = None,
        point_batch: int = 500,
        blob_batch_bytes: int = 64 * 1024 * 1024,
        blob_validator: BlobStructureValidator | None = None,
    ) -> None:
        """
        Args:
            facade (CollectionTransferFacade): The store gateway (id-remapped restore writes).
            reader (BundleReader): The validated bundle reader (call ``validate`` first).
            progress (ProgressFn | None): Optional ``(stage, percent)`` callback.
            on_created (CreatedFn | None): Optional hook awaited with the new collection's id right
                after it is created (the caller records it, so an unfinished import names it).
            point_batch (int): How many points to accumulate before an upsert (bounds memory).
            blob_batch_bytes (int): Byte budget for the blob restore — accumulate blob bytes only up
                to this many, then flush to S3 and release. Bounds peak resident memory to roughly one
                batch (mirroring the exporter's one-blob-at-a-time streaming), NOT the whole bundle.
            blob_validator (BlobStructureValidator | None): The structural graph-blob validator run
                on the bundle's stored pipeline/search blobs BEFORE any write (a fresh one when
                omitted) — the same fail-fast every other write path enforces.
        """
        self._facade = facade
        self._reader = reader
        self._progress = progress or (lambda _stage, _pct: None)
        self._on_created = on_created
        self._blob_validator = blob_validator or BlobStructureValidator()
        self._rows = RowRestorer(facade, reader, blob_batch_bytes=blob_batch_bytes)
        self._points = PointRestorer(
            facade, reader, point_batch=point_batch, to_point=self._to_point
        )
        # Whether the bundle's content sparse vectors must be re-encoded (set from its contract).
        self._content_sparse_needed = False

    async def run(self, target_name: str | None = None) -> ImportResult:
        """
        Import the bundle as a new collection.

        Args:
            target_name (str | None): A caller-chosen name; falls back to the bundle's name. Either
                way a collision is resolved by appending a suffix (never an overwrite).

        Returns:
            ImportResult: The new collection id/name and the restored row counts.
        """
        manifest = self._reader.manifest
        # A bundle carries masks, never keys: they are imported blank and named for re-entry.
        contract, secrets_to_reenter = ImportedSecrets.clear(self._reader.read_collection())
        self._content_sparse_needed = ImportContentSparse.needed(contract)

        # Fail-fast BEFORE any write: a malformed/hostile bundle's graph blobs must be rejected here,
        # exactly like every other write boundary, never stored verbatim to brick the new collection.
        self._validate_contract_blobs(contract)

        name = await self._resolve_name(target_name or contract.name)

        # Everything from the collection create onward runs under ONE rollback guard: a failure at any
        # step — create, the id-remap build, or the staged restore — deletes the half-built collection,
        # so not even an empty collection + schema is ever left behind (the feature's headline promise).
        created = None
        try:
            # 1. Create the new collection + schema (fresh id + fresh autoincrement field ids).
            fields = [
                RowDeserializer.metadata_field(row)
                for row in self._reader.iter_rows(BundlePaths.METADATA_FIELDS)
            ]
            created = await self._facade.create_collection(
                self._collection_row(contract, name, fields), fields
            )
            if self._on_created is not None:
                await self._on_created(created.id)
            self._progress("collection", 5)

            # The bundle's collection.json can carry a (redacted) config-version history, but the
            # import DELIBERATELY does NOT restore it: create_collection already minted the new
            # collection's own fresh v1 'creation' snapshot, and inserting historical version rows
            # would need a store-facade write this transfer engine intentionally does not own (strict
            # export/import scope). Make the drop EXPLICIT rather than a silent loss.
            if contract.config_versions:
                self.logger.info(
                    f"Bundle carries {len(contract.config_versions)} historical config version(s); "
                    f"import does NOT restore config history — the new collection starts at its "
                    f"fresh v1 'creation' snapshot (restoring historical rows is out of the transfer "
                    f"engine's scope)."
                )

            # 2. Build the id-remap plan (fresh ids for every entity) from the created schema + bundle.
            field_ids = await self._facade.field_id_map(created.id)
            ctx = RemapBuilder.build(self._reader, field_ids)

            # 3. Staged restore, capturing what was ACTUALLY restored (not what the manifest claims).
            restored = await self._restore(created.id, ctx, manifest.dense_dim)
            restored["metadata_fields"] = len(fields)

            # 4. Reconcile the manifest's DECLARED counts against the rows truly restored. A data file
            #    silently absent from the bundle (not listed in manifest.files, so the reader never
            #    checksums it) streams as an empty table while the manifest still claims a non-zero
            #    count — fail loudly here instead of reporting a false success with phantom counts.
            self._reconcile_counts(manifest.counts, restored)
        except Exception as exc:
            # Only an in-process failure rolls back. A cancellation (an arq timeout, a shutdown) is a
            # BaseException that passes through: the collection stays, tagged as incomplete.
            if created is not None:
                self.logger.exception(
                    f"Import failed for new collection {created.id}; rolling back"
                )
                await self._facade.rollback_collection(created.id)
            raise CollectionImportError(
                f"import failed and was rolled back: {ValidationMessage.describe(exc)}"
            ) from exc

        self._progress("done", 100)
        self.logger.info(f"Imported bundle into new collection {created.id} ('{name}')")
        if secrets_to_reenter:
            self.logger.warning(f"Imported without their keys, to re-enter: {secrets_to_reenter}")
        return ImportResult(
            collection_id=created.id,
            collection_name=name,
            counts=restored,
            secrets_to_reenter=secrets_to_reenter,
        )

    def _validate_contract_blobs(self, contract: CollectionContractModel) -> None:
        """
        Structurally validate the bundle's stored pipeline + search graph blobs BEFORE persisting.

        Mirrors the app's write-boundary fail-fast (build + graph validation, plus the SearchResult
        terminal contract for search) so an import cannot store a graph the normal create/update path
        would reject. The failure NAMES which blob is broken and why. An empty ``{}`` search blob is
        the stock default ("use the built-in search pipeline") and is left untouched.

        Args:
            contract (CollectionContractModel): The bundle's collection contract (pipeline + search).

        Raises:
            CollectionImportError: When the pipeline blob, or a non-empty search blob, is invalid.
        """
        # 1. The ingest pipeline blob must build + pass structural validation. An exported blob is the
        #    STORED one (version-stamped, possibly an older engine shape), so heal it to the current
        #    engine first, exactly as the app does on every read — the pure builder forbids the stamp.
        try:
            self._blob_validator.validate_ingest(BlobNormalizer.normalize(contract.pipeline))
        except BlobNormalizationError as exc:
            raise CollectionImportError(f"bundle pipeline blob cannot be migrated: {exc}") from exc
        except BlobValidationError as exc:
            raise CollectionImportError(f"bundle pipeline blob {exc}") from exc

        # 2. The search blob: {} means "use the stock default" (valid, nothing stored); any other
        #    value must be a genuine search graph (structure + SearchResult terminal).
        if contract.search:
            try:
                self._blob_validator.validate_search(contract.search)
            except BlobValidationError as exc:
                raise CollectionImportError(f"bundle search blob {exc}") from exc

    async def _resolve_name(self, desired: str) -> str:
        """Return ``desired`` if free, else append an ' (imported[ N])' suffix until it is unique."""
        if not await self._facade.name_taken(desired):
            return desired
        candidate = f"{desired} (imported)"
        counter = 2
        while await self._facade.name_taken(candidate):
            candidate = f"{desired} (imported {counter})"
            counter += 1
        return candidate

    @classmethod
    def _collection_row(
        cls, contract: CollectionContractModel, name: str, fields: list[MetadataField]
    ) -> Collection:
        """Build the new Collection row from the bundle contract (fresh id assigned by the DB).

        ``title_field`` is a soft reference to a document-scope field; a bundle whose setting names no
        such field among the restored ``fields`` (tampered/hand-built) gets it dropped to NULL with a
        warning — the uniform dangling-reference policy — never stored pointing at nothing.
        """
        title_field = cls._restorable_title_field(contract.title_field, fields)
        return Collection(
            name=name,
            supported_formats=list(contract.supported_formats),
            tags=[*contract.tags, INCOMPLETE_IMPORT_TAG],  # flagged until the transfer is DONE
            max_file_size_bytes=contract.max_file_size_bytes,
            job_timeout_seconds=contract.job_timeout_seconds,
            trace_verbosity=contract.trace_verbosity,
            needs_reindex=contract.needs_reindex,
            indexed_signature=contract.indexed_signature,
            indexed_embed_signature=contract.indexed_embed_signature,
            title_field=title_field,
            pipeline=contract.pipeline,
            search=contract.search,
        )

    @classmethod
    def _restorable_title_field(
        cls, title_field: str | None, fields: list[MetadataField]
    ) -> str | None:
        """Return ``title_field`` when it names a restored document-scope field, else None (logged)."""
        # 1. Unset (incl. every legacy bundle) → nothing to check.
        if title_field is None:
            return None

        # 2. Keep it only when it resolves to a document-scope field of the restored schema.
        if any(f.field_name == title_field and f.scope == FieldScope.DOCUMENT for f in fields):
            return title_field
        cls.logger.warning(
            f"Bundle title_field '{title_field}' names no document-scope field of the restored "
            f"schema — dropping it to NULL; import proceeds."
        )
        return None

    async def _restore(
        self, collection_id: uuid.UUID, ctx: RemapContext, dense_dim: int
    ) -> dict[str, int]:
        """Stage the whole restore in FK order (blobs first, vectors last), remapping every id.

        Returns the count of rows/objects actually restored per manifest-tracked domain, so the
        caller can reconcile them against the manifest's declared counts (a missing data file leaves
        a zero here that must not be papered over by the manifest's claim).
        """
        counts: dict[str, int] = {}

        # 1. Blobs BEFORE any row that references them (document/page/figure blob FKs are not deferred).
        counts["blobs"] = await self._restore_blobs()
        self._progress("blobs", 20)

        # 2. The catalogue + document-scope metadata + pages.
        counts["documents"] = await self._rows.table(
            BundlePaths.DOCUMENTS, ctx, lambda d, c: RowDeserializer.document(d, collection_id, c)
        )
        await self._rows.metadata(BundlePaths.DOCUMENT_METADATA, ctx, chunk_scope=False)
        counts["pages"] = await self._rows.table(BundlePaths.PAGES, ctx, RowDeserializer.page)
        self._progress("documents", 40)

        # 3. The IR — blocks, then their details, then enrichments (each a full-table tx).
        counts["blocks"] = await self._rows.table(BundlePaths.IR_BLOCKS, ctx, RowDeserializer.block)
        await self._rows.table(BundlePaths.IR_TABLES, ctx, RowDeserializer.block_table)
        await self._rows.table(BundlePaths.IR_FIGURES, ctx, RowDeserializer.block_figure)
        counts["enrichments"] = await self._rows.table(
            BundlePaths.IR_ENRICHMENTS, ctx, RowDeserializer.block_enrichment
        )
        self._progress("ir", 60)

        # 4. The chunks, their composition, and generated metadata. A legacy bundle may still carry
        #    ir_enrichment_attempts / entity_mentions files (both write-dead tables, since removed);
        #    they are simply not restored — the reader never reads them, and the manifest's retained
        #    entity_mentions count stays 0, so reconciliation holds (0 == 0).
        counts["chunks"] = await self._rows.table(BundlePaths.CHUNKS, ctx, RowDeserializer.chunk)
        await self._rows.table(BundlePaths.CHUNK_BLOCKS, ctx, RowDeserializer.chunk_block)
        await self._rows.metadata(BundlePaths.CHUNK_METADATA, ctx, chunk_scope=True)
        self._progress("chunks", 80)

        # 5. The vectors — the point id is the chunk's NEW id (kept == chunk.id), and its payload
        #    document_id is remapped too, so search resolves back to the restored rows.
        counts["points"] = await self._points.restore(
            collection_id, ctx, dense_dim, content_sparse_needed=self._content_sparse_needed
        )
        self._progress("vectors", 98)
        return counts

    @staticmethod
    def _reconcile_counts(declared: TransferCounts, restored: dict[str, int]) -> None:
        """
        Fail the import if the manifest's declared counts diverge from what was truly restored.

        Args:
            declared (TransferCounts): The manifest's per-domain claim.
            restored (dict[str, int]): The rows/objects actually restored per domain.

        Raises:
            CollectionImportError: When any declared count differs from the restored count (a data
                file absent from the bundle, or a partial restore) — named per offending domain.
        """
        # 1. Diff every manifest-tracked domain against the actual restore.
        expected = declared.model_dump()
        discrepancies = [
            f"{domain} (manifest {expected[domain]} != restored {restored.get(domain, 0)})"
            for domain in expected
            if expected[domain] != restored.get(domain, 0)
        ]

        # 2. Any mismatch is a broken/incomplete bundle — refuse it loudly (the caller rolls back).
        if discrepancies:
            raise CollectionImportError(
                "manifest count reconciliation failed — a declared data file was missing or a "
                f"restored count diverged: {', '.join(discrepancies)}"
            )

    async def _restore_blobs(self) -> int:
        """Restore the blobs, streamed in bounded byte-budget batches (see ``RowRestorer.blobs``).

        Returns:
            int: How many blob registry rows were restored (for the manifest reconciliation).
        """
        return await self._rows.blobs()

    @classmethod
    def _to_point(cls, record: dict[str, Any], ctx: RemapContext) -> QdrantPoint | None:
        """
        Rebuild a QdrantPoint under REMAPPED ids: point id = the chunk's new UUID (so it still equals
        chunk.id), and the payload document_id is remapped too. A point whose chunk is unknown (an
        orphan not in the chunk map) is skipped. Dense (list) vs sparse ({...}) vectors are split.

        A payload ``document_id`` that resolves to no restored document is a STALE reference: rather
        than restore a wrong foreign id, the key is DROPPED from the payload (logged) so search never
        resolves a point to a document that isn't there.
        """
        new_chunk_id = ctx.chunks.get(record["id"])
        if new_chunk_id is None:
            return None
        dense: dict[str, list[float]] = {}
        sparse: dict[str, SparseVec] = {}
        for name, vector in (record.get("vectors") or {}).items():
            if isinstance(vector, dict):
                sparse[name] = SparseVec(indices=vector["indices"], values=vector["values"])
            else:
                dense[name] = list(vector)
        payload = dict(record.get("payload") or {})
        old_document_id = payload.get("document_id")
        if old_document_id is not None:
            new_document_id = ctx.documents.get(old_document_id)
            if new_document_id is None:
                cls.logger.warning(
                    f"Point {record['id']} payload references unknown document_id "
                    f"'{old_document_id}' — dropping the stale reference (no such restored document) "
                    f"rather than keeping a wrong foreign id."
                )
                payload.pop("document_id", None)
            else:
                payload["document_id"] = str(new_document_id)
        return QdrantPoint(point_id=str(new_chunk_id), payload=payload, dense=dense, sparse=sparse)


__all__ = ["CollectionImporterV1"]
