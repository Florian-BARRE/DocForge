# ====== Code Summary ======
# Pydantic models for the document explorer — the READ surface over one collection's documents:
# the catalogue list item, the per-document facts + resolved metadata, a page's render reference,
# and a chunk with its composition + generated metadata. The IR models live in models_ir.py.

# ====== Standard Library Imports ======
import uuid
from datetime import datetime
from typing import Any

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field

# ====== Internal Project Imports ======
from config import RUNTIME_CONFIG
from shared_libs.public_models import FieldOrigin
from shared_libs.services.db.postgresql.tables import DocumentStatus, SourceKind

# ====== Local Project Imports ======
from ..jobs.models import JobWait


class MetadataValue(BaseModel):
    """
    One resolved metadata value — the field NAME (joined from the collection schema), the stored
    value, and the origin that actually filled THIS value (user upload / pipeline / metagen).
    """

    field_name: str = Field(description="The schema field this value fills.")
    value: Any = Field(description="The stored JSON value (typed by the field).")
    origin: FieldOrigin = Field(description="Who filled it: user / system / generated.")


class DocumentListItem(BaseModel):
    """One row of a collection's document catalogue (the browse list)."""

    id: str = Field(description="The document's UUID.")
    filename: str = Field(description="The uploaded file name.")
    format: str = Field(description="The file extension (pdf, docx, …).")
    status: DocumentStatus = Field(
        description="Ingestion lifecycle: pending/processing/waiting/done/failed/cancelled."
    )
    page_count: int | None = Field(default=None, description="Pages once parsed (None before).")
    file_size: int = Field(description="Original size in bytes.")
    created_at: datetime | None = Field(default=None, description="Admission timestamp.")
    title: str = Field(description="Parser-learned title ('' before parse).")
    display_title: str = Field(
        default="",
        description="The title to SHOW for this document: the value of the collection's "
        "title_field when configured and non-empty on this document, else the parsed 'title'.",
    )
    language: str | None = Field(default=None, description="Detected language (None before parse).")
    enabled: bool = Field(
        description="Document-level searchability toggle; False hides all its chunks from retrieval."
    )
    chunk_count: int | None = Field(
        default=None,
        description="Chunks persisted at ingestion (0 = empty; None = unknown/legacy or not yet run).",
    )
    warning_reason: str | None = Field(
        default=None,
        description="Non-fatal warning on a DONE document (e.g. a 0-chunk run); None when none.",
    )


class DocumentDetail(BaseModel):
    """A document's full facts plus its resolved document-level metadata."""

    id: str = Field(description="The document's UUID.")
    collection_id: str = Field(description="Owning collection.")
    filename: str = Field(description="The uploaded file name.")
    format: str = Field(description="The file extension.")
    mime_type: str = Field(description="The upload's declared content type.")
    file_size: int = Field(description="Original size in bytes.")
    page_count: int | None = Field(default=None, description="Pages once parsed.")
    language: str | None = Field(default=None, description="Detected document language.")
    title: str = Field(description="Parser-learned title ('' before parse).")
    display_title: str = Field(
        default="",
        description="The title to SHOW for this document: the value of the collection's "
        "title_field when configured and non-empty on this document, else the parsed 'title'.",
    )
    source_kind: SourceKind = Field(description="Acquisition routing: digital_born/scanned/mixed.")
    status: DocumentStatus = Field(description="Ingestion lifecycle state.")
    source_hash: str = Field(description="Content address of the original bytes (blob key).")
    pdf_blob_hash: str | None = Field(
        default=None, description="Canonical PDF view blob (or None)."
    )
    simhash: str | None = Field(default=None, description="Near-duplicate signature (or None).")
    pipeline_version: str = Field(description="Pipeline config identity the run used.")
    created_at: datetime | None = Field(default=None, description="Admission timestamp.")
    enabled: bool = Field(
        description="Document-level searchability toggle; False hides all its chunks from retrieval."
    )
    chunk_count: int | None = Field(
        default=None,
        description="Chunks persisted at ingestion (0 = empty; None = unknown/legacy or not yet run).",
    )
    warning_reason: str | None = Field(
        default=None,
        description="Non-fatal warning on a DONE document (e.g. a 0-chunk run); None when none.",
    )
    failure_reason: str | None = Field(
        default=None,
        description="Why ingestion did not succeed (the failing job's error message), surfaced on a "
        "failed/cancelled document so the detail page can explain it; None when it did not fail. "
        "A caller without read_technical gets the failure's public category and the job reference "
        "instead of the raw message.",
    )
    wait: JobWait | None = Field(
        default=None,
        description="Why and until when the document's ingestion is parked; set only while its "
        "status is 'waiting' (the same object as the job's `wait`).",
    )
    searchable: bool = Field(
        description="Whether the document is actually retrievable RIGHT NOW — enabled AND fully "
        "ingested (status done) AND not known-empty. A failed or 0-chunk document is never searchable, "
        "regardless of the 'enabled' toggle (which is only the user's intent).",
    )
    metadata: list[MetadataValue] = Field(
        default_factory=list, description="Document-level values (declared and generated)."
    )


class PageInfo(BaseModel):
    """One page's geometry, routing and its render blob reference."""

    page_number: int = Field(
        description="0-based page INDEX (first page = 0) — NOT the reader's page number; for that "
        "use 'page_label'."
    )
    # Always set by this server; defaulted only so the field is optional in the published contract
    # (an SDK on this version must still parse a pre-0.23 server's pages, which lack it).
    page_label: int | None = Field(
        default=None,
        description="1-based page number as a reader counts it (= page_number + 1). Named "
        "page_label here because 'page_number' predates it with a 0-based meaning.",
    )
    width: float | None = Field(default=None, description="Page width in points (None if unknown).")
    height: float | None = Field(
        default=None, description="Page height in points (None if unknown)."
    )
    is_scanned: bool = Field(description="Whether this page was routed as image-only (OCR/VLM).")
    language: str | None = Field(default=None, description="Per-page detected language.")
    render_blob_hash: str | None = Field(
        default=None, description="Blob of the rasterized page (None when render was off)."
    )


class ChunkInfo(BaseModel):
    """One retrieval chunk — enriched text, composition (block ids) and generated metadata."""

    id: str = Field(description="The chunk UUID (doubles as the Qdrant point id).")
    chunk_index: int = Field(description="Position of the chunk within the document.")
    text: str = Field(description="The enriched, embedded text.")
    token_count: int = Field(description="Token length of the enriched text.")
    is_indexed: bool = Field(description="Whether the chunk is upserted into Qdrant.")
    role: str = Field(
        description="Structural classification (body/header_footer/toc/boilerplate) set by the pipeline."
    )
    enabled: bool = Field(
        description="Effective searchability: enabled_override when set, else the role's default."
    )
    heading_path: list[str] = Field(
        default_factory=list,
        description="The chunk's section breadcrumb (outer→inner headings); [] when none.",
    )
    page: int | None = Field(
        default=None,
        description="0-based page index of the chunk's primary (leading) block; None when it has no "
        "located block.",
    )
    page_number: int | None = Field(
        default=None,
        description="1-based page number as a reader counts it (= page + 1); None when 'page' is.",
    )
    strategy: str = Field(description="The chunking strategy that produced it.")
    parent_id: str | None = Field(default=None, description="Parent chunk (hierarchical chunking).")
    block_ids: list[str] = Field(
        default_factory=list, description="Composing IR block ids, in assembly (position) order."
    )
    metadata: list[MetadataValue] = Field(
        default_factory=list, description="Per-chunk generated metadata values."
    )


class ChunkEnabledPatch(BaseModel):
    """The desired searchability state for one chunk (its enabled_override)."""

    enabled: bool = Field(description="True to make the chunk searchable, False to hide it.")


class BulkChunkEnabledPatch(BaseModel):
    """Toggle several chunks' searchability to the same state in one call (the UI's multi-select)."""

    chunk_ids: list[uuid.UUID] = Field(
        min_length=1,
        # Read at import, not injected: this bound is part of the OpenAPI contract, fixed when the
        # model class is declared (before the composition root runs).
        max_length=RUNTIME_CONFIG.EXPLORER_MAX_BULK_CHUNK_IDS,
        description="The chunks to toggle (at least one; capped at the server bulk-selection ceiling).",
    )
    enabled: bool = Field(description="The state to apply to every listed chunk.")


class ChunkEnabledResult(BaseModel):
    """
    The outcome of toggling one chunk's searchability.

    Attributes:
        chunk_id (str): The toggled chunk.
        enabled (bool): The recomputed EFFECTIVE state (override ?? role default).
        reindex_required (bool): True only when enabling a chunk that was never embedded — it has
            no Qdrant point, so it is NOT searchable until a later on-demand re-embed runs.
        search_sync_pending (bool): True when Postgres committed the toggle but the Qdrant payload
            flip failed — the search store is stale until a re-run/backfill reconciles it. Meaningful
            on the SINGLE-chunk route (the whole response); in a bulk response the request-level flag
            on ``BulkChunkEnabledResponse`` is authoritative and this stays False on nested results.
        search_sync_error (str | None): The Qdrant failure message when ``search_sync_pending``.
    """

    chunk_id: str = Field(description="The toggled chunk's UUID.")
    enabled: bool = Field(description="The recomputed effective searchability state.")
    reindex_required: bool = Field(
        description="True when a never-embedded chunk was enabled — needs a deferred re-embed."
    )
    search_sync_pending: bool = Field(
        default=False,
        description="Postgres committed but the Qdrant sync failed — stale until reconciled.",
    )
    search_sync_error: str | None = Field(
        default=None,
        description="Why the search-store sync failed when search_sync_pending is set: the raw "
        "message for a caller with read_technical, else a fixed sentence and the request's "
        "correlation id.",
    )


class BulkChunkEnabledResponse(BaseModel):
    """
    The per-chunk outcomes of a bulk toggle plus the ids that did not resolve to a chunk.

    Attributes:
        results (list[ChunkEnabledResult]): One outcome per KNOWN chunk.
        not_found (list[str]): Requested ids with no matching chunk (skipped, not an error).
        search_sync_pending (bool): True when Postgres committed the toggles but the Qdrant payload
            sync failed — the search store is stale until a re-run/backfill reconciles it. The
            request-level truth for the batch (never a false full-success).
        search_sync_error (str | None): The Qdrant failure message when ``search_sync_pending``.
    """

    results: list[ChunkEnabledResult] = Field(
        default_factory=list, description="One outcome per known chunk."
    )
    not_found: list[str] = Field(
        default_factory=list, description="Requested ids with no matching chunk."
    )
    search_sync_pending: bool = Field(
        default=False,
        description="Postgres committed but the Qdrant sync failed — stale until reconciled.",
    )
    search_sync_error: str | None = Field(
        default=None,
        description="Why the search-store sync failed when search_sync_pending is set: the raw "
        "message for a caller with read_technical, else a fixed sentence and the request's "
        "correlation id.",
    )


__all__ = [
    "MetadataValue",
    "DocumentListItem",
    "DocumentDetail",
    "PageInfo",
    "ChunkInfo",
    "ChunkEnabledPatch",
    "BulkChunkEnabledPatch",
    "ChunkEnabledResult",
    "BulkChunkEnabledResponse",
]
