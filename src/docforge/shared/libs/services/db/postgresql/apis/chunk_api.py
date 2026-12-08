# ====== Code Summary ======
# ChunkApi — the data-access API for the chunk domain: the chunks (enriched text), their composition
# (chunk_block, the IR blocks that form each), and the chunk-level derived rows (generated metadata).
# `get_by_ids` is the hydration path after a Qdrant search; `get_composition_for_document` lets a
# caller recompute the raw chunks from their blocks.

# ====== Standard Library Imports ======
import uuid
from collections.abc import Sequence
from typing import Any

# ====== Third-Party Library Imports ======
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

# ====== Internal Project Imports ======
from shared_libs.public_models import FieldOrigin

from ..tables import (
    Block,
    Chunk,
    ChunkBlock,
    ChunkMetadata,
    Document,
    MetadataField,
)


class ChunkApi:
    """Static data-access API for the chunks, their composition and their derived rows."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ChunkApi is a static-only class and cannot be instantiated.")

    @staticmethod
    async def persist_chunks(
        session: AsyncSession,
        chunks: Sequence[Chunk],
        composition: Sequence[ChunkBlock],
        *,
        metadata: Sequence[ChunkMetadata] = (),
    ) -> None:
        """
        Persist a document's chunks and everything hanging off them, in foreign-key order.

        Args:
            session (AsyncSession): The unit of work.
            chunks (Sequence[Chunk]): The chunks (their ids double as Qdrant point ids).
            composition (Sequence[ChunkBlock]): The chunk ↔ block memberships.
            metadata (Sequence[ChunkMetadata]): Per-chunk generated metadata values.
        """
        # 1. Chunks first — the composition and derived rows reference them (and chunk.parent_id
        #    self-references, so all chunks must exist before the links resolve).
        session.add_all(list(chunks))
        await session.flush()
        # 2. Composition + derived rows.
        session.add_all([*composition, *metadata])

    @staticmethod
    async def get_by_ids(session: AsyncSession, chunk_ids: Sequence[uuid.UUID]) -> list[Chunk]:
        """Fetch chunks by id — the hydration path after a Qdrant search."""
        if not chunk_ids:
            return []
        result = await session.execute(select(Chunk).where(Chunk.id.in_(chunk_ids)))
        return list(result.scalars().all())

    @staticmethod
    async def count_by_collections(
        session: AsyncSession, collection_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, int]:
        """
        Return the chunk count of each collection in ONE grouped query (no per-collection N+1).

        The fleet-dashboard chunk-count, read straight from Postgres (the truth) rather than a
        per-collection Qdrant round-trip. Counts chunk rows via their document's collection; a
        collection with no chunks is absent from the map (the caller defaults it to 0).

        Args:
            session (AsyncSession): The unit of work.
            collection_ids (Sequence[uuid.UUID]): The collections to count (empty → empty map).

        Returns:
            dict[uuid.UUID, int]: collection id → its chunk count (collections with 0 omitted).
        """
        # 1. Nothing to count — skip the round-trip.
        if not collection_ids:
            return {}
        # 2. One joined GROUP BY: chunk → document → collection, the whole fleet in a single scan.
        result = await session.execute(
            select(Document.collection_id, func.count(Chunk.id))
            .join(Chunk, Chunk.document_id == Document.id)
            .where(Document.collection_id.in_(collection_ids))
            .group_by(Document.collection_id)
        )
        return {collection_id: count for collection_id, count in result.all()}

    @staticmethod
    async def collections_for_chunks(
        session: AsyncSession, chunk_ids: Sequence[uuid.UUID]
    ) -> list[uuid.UUID]:
        """
        Return the distinct collections owning a set of chunks (via their documents).

        The authorization gate uses this to scope a chunk-mutating request: a scoped key may only
        touch chunks whose documents live in a collection it owns.

        Args:
            session (AsyncSession): The unit of work.
            chunk_ids (Sequence[uuid.UUID]): The chunks the request targets.

        Returns:
            list[uuid.UUID]: The distinct owning collection ids (empty when no chunk matches).
        """
        # 1. Nothing to resolve — an empty target set owns no collection.
        if not chunk_ids:
            return []
        # 2. One joined query maps every chunk to its document's collection, de-duplicated.
        result = await session.execute(
            select(Document.collection_id)
            .join(Chunk, Chunk.document_id == Document.id)
            .where(Chunk.id.in_(chunk_ids))
            .distinct()
        )
        return list(result.scalars())

    @staticmethod
    async def get_for_document(
        session: AsyncSession,
        document_id: uuid.UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Chunk]:
        """
        Return a document's chunks in ``chunk_index`` order, optionally one page of them.

        Args:
            session (AsyncSession): The unit of work.
            document_id (uuid.UUID): The document whose chunks are returned.
            limit (int | None): Page size; None returns every chunk from ``offset`` on.
            offset (int): Chunks to skip (in chunk_index order).

        Returns:
            list[Chunk]: The chunks of the requested page.
        """
        statement = (
            select(Chunk)
            .where(Chunk.document_id == document_id)
            .order_by(Chunk.chunk_index)
            .offset(offset)
        )
        if limit is not None:
            statement = statement.limit(limit)
        result = await session.execute(statement)
        return list(result.scalars().all())

    @staticmethod
    async def count_for_document(session: AsyncSession, document_id: uuid.UUID) -> int:
        """Return how many chunks a document has (the paginated chunk listing's total)."""
        result = await session.execute(
            select(func.count()).select_from(Chunk).where(Chunk.document_id == document_id)
        )
        return int(result.scalar_one())

    @staticmethod
    async def get_index_for_document(
        session: AsyncSession, document_id: uuid.UUID
    ) -> list[tuple[uuid.UUID, int, str, bool | None, list[str] | None, int | None]]:
        """
        Return every chunk of a document as (id, chunk_index, role, enabled_override, heading_path,
        last_reading_order).

        Column-only — no chunk text is loaded — so the neighbour walk and the outline's heading→chunk
        link can scan a whole document cheaply. ``last_reading_order`` is the highest reading order of
        the chunk's blocks (None for a chunk with no block composition): it places the chunk in the
        document structurally, so a heading links by position rather than by its (repeatable) text.
        Ordered by ``chunk_index``.

        Args:
            session (AsyncSession): The unit of work.
            document_id (uuid.UUID): The document whose chunk index is returned.

        Returns:
            list[tuple[uuid.UUID, int, str, bool | None, list[str] | None, int | None]]: One row per
            chunk.
        """
        result = await session.execute(
            select(
                Chunk.id,
                Chunk.chunk_index,
                Chunk.role,
                Chunk.enabled_override,
                Chunk.heading_path,
                func.max(Block.reading_order),
            )
            .outerjoin(ChunkBlock, ChunkBlock.chunk_id == Chunk.id)
            .outerjoin(Block, Block.id == ChunkBlock.block_id)
            .where(Chunk.document_id == document_id)
            .group_by(Chunk.id)
            .order_by(Chunk.chunk_index)
        )
        return [(row[0], row[1], row[2], row[3], row[4], row[5]) for row in result.all()]

    @staticmethod
    async def get_indexed_ids_for_document(
        session: AsyncSession, document_id: uuid.UUID
    ) -> list[uuid.UUID]:
        """
        Return the ids of a document's INDEXED chunks — the Qdrant point ids to patch.

        Only indexed chunks own a point, so this is the exact set a payload denormalisation
        (document-scope filterable metadata → chunk payload) may target. Id-only, no text loaded.

        Args:
            session (AsyncSession): The unit of work.
            document_id (uuid.UUID): The document whose indexed chunk ids are returned.

        Returns:
            list[uuid.UUID]: The indexed chunk ids (each equals its Qdrant point id).
        """
        result = await session.execute(
            select(Chunk.id).where(Chunk.document_id == document_id, Chunk.is_indexed.is_(True))
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_block_locations_for_chunks(
        session: AsyncSession, chunk_ids: Sequence[uuid.UUID]
    ) -> list[tuple[uuid.UUID, str, int | None, list[float]]]:
        """
        Return (chunk_id, block_id, page, bbox) for a set of chunks — the search-hit location read.

        Joins chunk_block → block so a hit can carry the page + bounding box of the blocks it was
        assembled from (enough for a UI to draw a box on the page image). Ordered by assembly
        ``position`` so the FIRST row per chunk is its primary (leading) block. The bbox is the
        block's stored, normalised [x0, y0, x1, y1] in [0, 1].

        ``page`` is ``None`` for a document that has no real pages (a page-less format — e.g. an HTML
        doc with no page render — whose blocks all carry the placeholder page index ``0``). The join
        to the owning document's ``page_count`` is what distinguishes "this document has no pages"
        (page → None) from "0-based index of the first page" (a genuine page 0, preserved).

        Args:
            session (AsyncSession): The unit of work.
            chunk_ids (Sequence[uuid.UUID]): The chunks to locate.

        Returns:
            list[tuple[uuid.UUID, str, int | None, list[float]]]: One row per (chunk, block), ordered
            by (chunk_id, position). ``page`` is None when the owning document has no pages. Empty
            when nothing matches.
        """
        if not chunk_ids:
            return []
        result = await session.execute(
            select(
                ChunkBlock.chunk_id,
                ChunkBlock.block_id,
                Block.page,
                Block.bbox,
                Document.page_count,
            )
            .join(Block, Block.id == ChunkBlock.block_id)
            .join(Document, Document.id == Block.document_id)
            .where(ChunkBlock.chunk_id.in_(chunk_ids))
            .order_by(ChunkBlock.chunk_id, ChunkBlock.position)
        )
        # A falsy page_count (0 or NULL) means the document has no real pages — the block's stored
        # page index is a placeholder, so report None rather than a misleading "page 1".
        return [(row[0], row[1], row[2] if row[4] else None, list(row[3])) for row in result.all()]

    @staticmethod
    async def get_composition_for_document(
        session: AsyncSession, document_id: uuid.UUID
    ) -> list[ChunkBlock]:
        """
        Return every chunk↔block membership of a document's chunks in ONE query.

        Ordered by (chunk_id, position) so a caller can group by chunk and keep the assembly
        order, avoiding a per-chunk N+1 when exploring a whole document's chunks.
        """
        result = await session.execute(
            select(ChunkBlock)
            .join(Chunk, ChunkBlock.chunk_id == Chunk.id)
            .where(Chunk.document_id == document_id)
            .order_by(ChunkBlock.chunk_id, ChunkBlock.position)
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_metadata_with_names_for_document(
        session: AsyncSession, document_id: uuid.UUID
    ) -> list[tuple[uuid.UUID, str, Any, FieldOrigin]]:
        """
        Return (chunk_id, field_name, value, origin) for a document's chunk metadata — export shape.

        The field NAME travels instead of the autoincrement ``field_id`` so a bundle stays portable:
        the importer re-resolves the value to the freshly-minted field id by name, never by the old
        integer key (which is re-assigned on the target server).
        """
        result = await session.execute(
            select(
                ChunkMetadata.chunk_id,
                MetadataField.field_name,
                ChunkMetadata.value,
                ChunkMetadata.origin,
            )
            .join(MetadataField, MetadataField.id == ChunkMetadata.field_id)
            .join(Chunk, Chunk.id == ChunkMetadata.chunk_id)
            .where(Chunk.document_id == document_id)
        )
        return [(row[0], row[1], row[2], row[3]) for row in result.all()]

    @staticmethod
    async def get_metadata_for_document(
        session: AsyncSession, document_id: uuid.UUID
    ) -> list[ChunkMetadata]:
        """
        Return every generated metadata value of a document's chunks in ONE query.

        Avoids a per-chunk N+1 when exploring a whole document's chunks — the caller groups
        the rows by chunk_id.
        """
        result = await session.execute(
            select(ChunkMetadata)
            .join(Chunk, ChunkMetadata.chunk_id == Chunk.id)
            .where(Chunk.document_id == document_id)
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_metadata_for_chunks(
        session: AsyncSession, chunk_ids: Sequence[uuid.UUID], field_names: Sequence[str]
    ) -> dict[uuid.UUID, dict[str, Any]]:
        """
        Return the named chunk-scope metadata values of a set of chunks in ONE query.

        The search / browse hydration reads a whole hit page's requested chunk-scope fields at once
        (``return_fields`` ``metadata.<field>``), never one query per hit.

        Args:
            session (AsyncSession): The unit of work.
            chunk_ids (Sequence[uuid.UUID]): The hit page's chunks.
            field_names (Sequence[str]): The chunk-scope field names to read.

        Returns:
            dict[uuid.UUID, dict[str, Any]]: chunk id → {field name → value}; a chunk with none of
                the fields set is absent from the map.
        """
        if not chunk_ids or not field_names:
            return {}
        result = await session.execute(
            select(ChunkMetadata.chunk_id, MetadataField.field_name, ChunkMetadata.value)
            .join(MetadataField, MetadataField.id == ChunkMetadata.field_id)
            .where(
                ChunkMetadata.chunk_id.in_(chunk_ids),
                MetadataField.field_name.in_(field_names),
            )
        )
        out: dict[uuid.UUID, dict[str, Any]] = {}
        for chunk_id, name, value in result.all():
            out.setdefault(chunk_id, {})[name] = value
        return out

    @staticmethod
    async def mark_indexed(session: AsyncSession, chunk_ids: Sequence[uuid.UUID]) -> None:
        """Flag chunks as indexed — called right after their Qdrant upsert succeeds."""
        if not chunk_ids:
            return
        await session.execute(update(Chunk).where(Chunk.id.in_(chunk_ids)).values(is_indexed=True))

    @staticmethod
    async def delete_for_document(session: AsyncSession, document_id: uuid.UUID) -> None:
        """Delete a document's chunks (cascades composition + derived rows) — the re-ingest purge."""
        await session.execute(delete(Chunk).where(Chunk.document_id == document_id))


__all__ = ["ChunkApi"]
