# ====== Code Summary ======
# DocumentsFacade — reading, inspecting and deleting documents. Inspection exposes everything for
# debugging: the raw IR vs the enriched IR (IRBundle), the stored (enriched) chunks with their
# composition (to recompute the raw form) and their generated metadata. Deletion is delegated to
# DocumentDeleter (the coherent cross-store order: Qdrant points first, PG cascade, then the
# reference-filtered blob purge, S3 last).

# ====== Standard Library Imports ======
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

# ====== Internal Project Imports ======
from loggerplusplus import LoggerClass

from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.apis import (
    BlobApi,
    ChunkApi,
    DocumentApi,
    DocumentQueryApi,
    DocumentQuerySpec,
    IRApi,
)
from shared_libs.services.db.postgresql.tables import (
    Chunk,
    ChunkBlock,
    ChunkMetadata,
    Document,
    DocumentMetadata,
    DocumentStatus,
    Page,
)
from shared_libs.services.db.qdrant import QdrantClient
from shared_libs.services.db.s3 import S3Client

# ====== Local Project Imports ======
from .document_deleter import DocumentDeleter
from .document_object_store import DocumentObjectStore
from .payloads import IRBundle
from .reading_payloads import ChunkIndexEntry, HeadingEntry


class DocumentsFacade(LoggerClass):
    """Document reading, inspection (raw vs enriched, chunks, traces) and coherent deletion."""

    def __init__(self, postgres: PostgresClient, qdrant: QdrantClient, s3: S3Client) -> None:
        LoggerClass.__init__(self)
        self._postgres = postgres
        self._qdrant = qdrant
        self._s3 = s3
        self._objects = DocumentObjectStore(s3)
        self._deleter = DocumentDeleter(postgres, qdrant, s3)

    # -------------------- catalogue --------------------
    async def get(self, document_id: uuid.UUID) -> Document | None:
        """Fetch a document by id."""
        async with self._postgres.session() as session:
            return await DocumentApi.get(session, document_id)

    async def get_by_ids(self, document_ids: Sequence[uuid.UUID]) -> list[Document]:
        """Bulk-fetch documents by id (the search-hydration source-identity read)."""
        async with self._postgres.session() as session:
            return await DocumentApi.get_by_ids(session, document_ids)

    async def get_filterable_metadata_for_documents(
        self, document_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, dict]:
        """Bulk filterable document-scope metadata for a set of documents (search hydration)."""
        async with self._postgres.session() as session:
            return await DocumentApi.get_filterable_metadata_for_documents(session, document_ids)

    async def list_for_collection(
        self,
        collection_id: uuid.UUID,
        status: DocumentStatus | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Document]:
        """Return a collection's documents, newest first — optionally status-filtered and paged."""
        async with self._postgres.session() as session:
            return await DocumentApi.list_for_collection(
                session, collection_id, status, limit, offset
            )

    async def count_for_collection(
        self, collection_id: uuid.UUID, status: DocumentStatus | None = None
    ) -> int:
        """Count a collection's documents (optionally status-filtered) — the estimate scope size."""
        async with self._postgres.session() as session:
            return await DocumentApi.count_for_collection(session, collection_id, status)

    async def count_failed(self, collection_id: uuid.UUID) -> int:
        """Count a collection's FAILED documents — the health verdict's ingestion-failure signal."""
        async with self._postgres.session() as session:
            return await DocumentApi.count_for_collection(
                session, collection_id, DocumentStatus.FAILED
            )

    async def count_by_collections(
        self, collection_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, int]:
        """Document count of each collection in ONE grouped query — the fleet-dashboard doc-count."""
        async with self._postgres.session() as session:
            return await DocumentApi.count_by_collections(session, collection_ids)

    async def count_chunks_by_collections(
        self, collection_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, int]:
        """Chunk count of each collection in ONE grouped query — the fleet-dashboard chunk-count."""
        async with self._postgres.session() as session:
            return await ChunkApi.count_by_collections(session, collection_ids)

    # -------------------- grid query --------------------
    async def query(
        self, collection_id: uuid.UUID, spec: DocumentQuerySpec, limit: int, offset: int
    ) -> tuple[list[Document], int]:
        """
        Return one filtered/sorted/paginated page of a collection's documents + the total match count.

        The page rows and the count run under the SAME predicates in one session, so the total the
        grid pager shows can never disagree with the rows it renders. Metadata bulk-load is a
        SEPARATE call (``get_metadata_for_documents``) keyed on the returned page ids — no N+1.

        Args:
            collection_id (uuid.UUID): The owning collection (always the first predicate).
            spec (DocumentQuerySpec): The fully-resolved filter + sort.
            limit (int): Page size (the caller clamps it to the configured ceiling).
            offset (int): Page offset (deep offsets are acceptable for v1; see the contract note).

        Returns:
            tuple[list[Document], int]: the page of rows, and the total number of matches.
        """
        async with self._postgres.session() as session:
            rows = await DocumentQueryApi.query(session, collection_id, spec, limit, offset)
            total = await DocumentQueryApi.count(session, collection_id, spec)
        return rows, total

    async def resolve_query_ids(
        self, collection_id: uuid.UUID, spec: DocumentQuerySpec, limit: int | None = None
    ) -> list[uuid.UUID]:
        """Return document ids matching a filter — the target set of a filter-selector (``limit``-bounded)."""
        async with self._postgres.session() as session:
            return await DocumentQueryApi.resolve_ids(session, collection_id, spec, limit)

    async def get_metadata_for_documents(
        self, document_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[DocumentMetadata]]:
        """Bulk-load every metadata value for a page of documents, grouped by document (no N+1)."""
        async with self._postgres.session() as session:
            return await DocumentApi.get_metadata_for_documents(session, document_ids)

    async def get_metadata(self, document_id: uuid.UUID) -> list[DocumentMetadata]:
        """Return the document's metadata values."""
        async with self._postgres.session() as session:
            return await DocumentApi.get_metadata(session, document_id)

    async def get_pages(self, document_id: uuid.UUID) -> list[Page]:
        """Return the document's pages, in order."""
        async with self._postgres.session() as session:
            return await DocumentApi.get_pages(session, document_id)

    # -------------------- inspection --------------------
    async def get_ir(self, document_id: uuid.UUID) -> IRBundle:
        """The full IR for inspection — raw blocks + details, and every enrichment."""
        async with self._postgres.session() as session:
            return IRBundle(
                blocks=await IRApi.get_blocks(session, document_id),
                tables=await IRApi.get_tables(session, document_id),
                figures=await IRApi.get_figures(session, document_id),
                enrichments=await IRApi.get_document_enrichments(session, document_id),
            )

    async def get_chunks(
        self, document_id: uuid.UUID, *, limit: int | None = None, offset: int = 0
    ) -> list[Chunk]:
        """The document's chunks (stored = the enriched, embedded form), in order — all, or a page."""
        async with self._postgres.session() as session:
            return await ChunkApi.get_for_document(session, document_id, limit=limit, offset=offset)

    async def count_chunks(self, document_id: uuid.UUID) -> int:
        """How many chunks the document has (the total behind a paginated chunk listing)."""
        async with self._postgres.session() as session:
            return await ChunkApi.count_for_document(session, document_id)

    async def get_chunk_index(self, document_id: uuid.UUID) -> list[ChunkIndexEntry]:
        """The document's chunks reduced to order/searchability/breadcrumb (no text), in order."""
        async with self._postgres.session() as session:
            rows = await ChunkApi.get_index_for_document(session, document_id)
        return [
            ChunkIndexEntry(
                id=chunk_id,
                chunk_index=chunk_index,
                role=role,
                enabled_override=enabled_override,
                heading_path=list(heading_path or []),
                last_reading_order=last_reading_order,
            )
            for chunk_id, chunk_index, role, enabled_override, heading_path, last_reading_order in rows
        ]

    async def get_headings(self, document_id: uuid.UUID) -> list[HeadingEntry]:
        """The document's HEADING blocks (text, level, page, reading order), in reading order."""
        async with self._postgres.session() as session:
            rows = await IRApi.get_headings(session, document_id)
        return [
            HeadingEntry(text=text or "", level=level, page=page, reading_order=reading_order)
            for text, level, page, reading_order in rows
        ]

    async def get_chunks_by_ids(self, chunk_ids: list[uuid.UUID]) -> list[Chunk]:
        """Fetch chunks by id — the search-graph hydration path (bulk read, read-only)."""
        async with self._postgres.session() as session:
            return await ChunkApi.get_by_ids(session, chunk_ids)

    async def get_chunk_metadata_for_chunks(
        self, chunk_ids: list[uuid.UUID], field_names: list[str]
    ) -> dict[uuid.UUID, dict[str, Any]]:
        """Bulk chunk-scope metadata values (named fields) of a hit page — one query, no N+1."""
        async with self._postgres.session() as session:
            return await ChunkApi.get_metadata_for_chunks(session, chunk_ids, field_names)

    async def get_block_locations_for_chunks(
        self, chunk_ids: list[uuid.UUID]
    ) -> dict[str, list[dict]]:
        """
        Bulk block locations (page + bbox) per chunk — the search-hit location read.

        Lets a search hit self-cite WHERE on the page it came from (so a UI can draw a box), in ONE
        query for the whole hit page. The bbox is the block's stored, normalised [x0, y0, x1, y1] in
        [0, 1] — the frontend multiplies by the page image dimensions.

        Args:
            chunk_ids (list[uuid.UUID]): The hydrated hit chunks to locate.

        Returns:
            dict[str, list[dict]]: chunk_id (str) → its blocks' ``{block_id, page, bbox}`` in
            assembly order (the first entry is the chunk's primary block). ``page`` is None for a
            page-less document (no page render). A chunk with no blocks is absent from the map.
        """
        if not chunk_ids:
            return {}
        async with self._postgres.session() as session:
            rows = await ChunkApi.get_block_locations_for_chunks(session, chunk_ids)
        grouped: dict[str, list[dict]] = {}
        for chunk_id, block_id, page, bbox in rows:
            grouped.setdefault(str(chunk_id), []).append(
                {"block_id": block_id, "page": page, "bbox": bbox}
            )
        return grouped

    async def collections_for_chunks(self, chunk_ids: list[uuid.UUID]) -> list[str]:
        """Distinct collections owning a set of chunks — the scope gate for chunk mutations."""
        async with self._postgres.session() as session:
            ids = await ChunkApi.collections_for_chunks(session, chunk_ids)
        return [str(collection_id) for collection_id in ids]

    async def get_document_chunk_composition(self, document_id: uuid.UUID) -> list[ChunkBlock]:
        """Every chunk's composition for a document, ordered by chunk then position (bulk)."""
        async with self._postgres.session() as session:
            return await ChunkApi.get_composition_for_document(session, document_id)

    async def get_document_chunk_metadata(self, document_id: uuid.UUID) -> list[ChunkMetadata]:
        """Every chunk's generated metadata for a document — one query, grouped by the caller."""
        async with self._postgres.session() as session:
            return await ChunkApi.get_metadata_for_document(session, document_id)

    # -------------------- blobs --------------------
    async def collections_for_blob(self, content_hash: str) -> list[str]:
        """Collections whose documents reference this blob — the scope gate for the byte route."""
        async with self._postgres.session() as session:
            ids = await BlobApi.collections_for_hash(session, content_hash)
        return [str(collection_id) for collection_id in ids]

    async def stream_blob(
        self, content_hash: str, chunk_size: int = 1024 * 1024
    ) -> tuple[AsyncIterator[bytes], str] | None:
        """
        Resolve a blob (by content hash) to a bounded byte-stream + its registered mime type.

        The bytes are pulled from S3 in bounded windows rather than buffered whole in memory, so a
        large blob (a multi-page PDF or a big original) streams straight to the HTTP response. The
        registry row is read first — an unknown hash returns None before any S3 read.

        Args:
            content_hash (str): The blob's content address (original, PDF, render or crop).
            chunk_size (int): The per-read window in bytes.

        Returns:
            tuple[AsyncIterator[bytes], str] | None: The byte-stream generator + the stored mime
            type, or None when the hash is unknown.
        """
        # 1. Resolve the registry row (mime type + S3 key); an unknown hash is a clean None.
        async with self._postgres.session() as session:
            row = await BlobApi.get(session, content_hash)
        if row is None:
            return None

        # 2. Hand back a generator that keeps the S3 client open for the whole iteration.
        return self._objects.stream(row.s3_key, chunk_size), row.mime_type

    async def read_source_bytes(self, source_hash: str) -> bytes:
        """A document's ORIGINAL uploaded bytes from S3 (key = source hash); a replay never reads it."""
        return await self._objects.read_source(source_hash)

    # -------------------- deletion --------------------
    async def delete(self, document_id: uuid.UUID) -> bool:
        """Delete a document everywhere — see ``DocumentDeleter.delete``.

        Returns:
            bool: Whether the document existed.
        """
        return await self._deleter.delete(document_id)

    async def delete_many(self, document_ids: Sequence[uuid.UUID]) -> int:
        """Delete a set of documents in bounded batches — see ``DocumentDeleter.delete_many``.

        Returns:
            int: How many documents actually existed and were deleted.
        """
        return await self._deleter.delete_many(document_ids)


__all__ = ["DocumentsFacade"]
