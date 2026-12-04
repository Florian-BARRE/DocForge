# ====== Code Summary ======
# ExplorerHelpers — the ORM-row → response-model mapping for the document explorer. Kept out of
# router.py so the routes stay pure orchestration (facade calls + 404 guards). Metadata rows carry a
# field_id, not a name, so mapping resolves names against the collection schema (built once per
# request into a {field_id: field_name} map).

# ====== Standard Library Imports ======
from collections.abc import Sequence

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.observability import CorrelationContext
from shared_libs.public_models import DisplayTitleResolver
from shared_libs.services.db.facades import ChunkToggle, IRBundle, ReplayFailureWarning
from shared_libs.services.db.postgresql.tables import (
    Chunk,
    ChunkMetadata,
    Document,
    DocumentMetadata,
    DocumentStatus,
    MetadataField,
    Page,
)

# ====== Local Project Imports ======
from ...libs.auth import AuthPrincipal
from ...libs.error_redaction import FailureDisclosure
from ...libs.reading import ChunkEnablement
from ..jobs.models import JobWait
from .models import (
    ChunkEnabledResult,
    ChunkInfo,
    DocumentDetail,
    DocumentListItem,
    MetadataValue,
    PageInfo,
)
from .models_ir import DocumentIRModel, IRBlock, IREnrichment, IRFigure, IRTable

# The fixed sentence a caller without read_technical gets for a failed search-store sync.
_SEARCH_SYNC_FAILED = (
    "The search store could not be updated; it stays stale until a re-run or a backfill "
    "reconciles it."
)


class ExplorerHelpers:
    """Static mapping helpers turning stored rows into the explorer's response models."""

    logger = loggerplusplus.bind(identifier="ExplorerHelpers")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ExplorerHelpers is a static-only class and cannot be instantiated.")

    # -------------------- metadata --------------------
    @staticmethod
    def field_names(schema: Sequence[MetadataField]) -> dict[int, str]:
        """Build the {field_id: field_name} map used to resolve metadata values."""
        return {row.id: row.field_name for row in schema}

    @classmethod
    def metadata_values(
        cls,
        rows: Sequence[DocumentMetadata | ChunkMetadata],
        names: dict[int, str],
    ) -> list[MetadataValue]:
        """Resolve each metadata row's field name (falling back to the id if the schema drifted)."""
        return [
            MetadataValue(
                field_name=names.get(row.field_id, f"field_{row.field_id}"),
                value=row.value,
                origin=row.origin,
            )
            for row in rows
        ]

    @staticmethod
    def display_title(
        document: Document,
        metadata_rows: Sequence[DocumentMetadata],
        names: dict[int, str],
        title_field: str | None,
    ) -> str:
        """Resolve a document's display title from its metadata and the collection's title_field.

        Args:
            document (Document): The document row (its ``title`` is the parsed fallback).
            metadata_rows (Sequence[DocumentMetadata]): The document's metadata value rows.
            names (dict[int, str]): The {field_id: field_name} map of the collection schema.
            title_field (str | None): The collection's configured title field, if any.

        Returns:
            str: The title_field value when set and non-empty, else the parsed title ('' when none).
        """
        # 1. Only the configured field's value matters — skip the map build when none is configured.
        if not title_field:
            return document.title or ""

        # 2. Name the values, then apply the single display-title rule.
        values = {names[row.field_id]: row.value for row in metadata_rows if row.field_id in names}
        return DisplayTitleResolver.resolve(document.title, values, title_field) or ""

    # -------------------- documents --------------------
    @staticmethod
    def list_item(document: Document, display_title: str | None = None) -> DocumentListItem:
        """Map a document row to a catalogue list item (``display_title`` defaults to the parsed title)."""
        return DocumentListItem(
            id=str(document.id),
            filename=document.filename,
            format=document.format,
            status=document.status,
            page_count=document.page_count,
            file_size=document.file_size,
            created_at=document.created_at,
            title=document.title,
            display_title=document.title if display_title is None else display_title,
            language=document.language,
            enabled=document.enabled,
            chunk_count=document.chunk_count,
            warning_reason=ReplayFailureWarning.served(document.warning_reason),
        )

    @classmethod
    def detail(
        cls,
        document: Document,
        metadata: list[MetadataValue],
        failure_reason: str | None = None,
        display_title: str | None = None,
        wait: JobWait | None = None,
    ) -> DocumentDetail:
        """Map a document row + resolved metadata to the full detail model.

        Args:
            document (Document): The document row.
            metadata (list[MetadataValue]): Its resolved document-level metadata values.
            failure_reason (str | None): The failing job's error, passed by the route only for a
                non-successful document; None otherwise.
            display_title (str | None): The resolved display title; None = the parsed title.
            wait (JobWait | None): The parked job's wait, passed only for a waiting document.
        """
        return DocumentDetail(
            id=str(document.id),
            collection_id=str(document.collection_id),
            filename=document.filename,
            format=document.format,
            mime_type=document.mime_type,
            file_size=document.file_size,
            page_count=document.page_count,
            language=document.language,
            title=document.title,
            display_title=document.title if display_title is None else display_title,
            source_kind=document.source_kind,
            status=document.status,
            source_hash=document.source_hash,
            pdf_blob_hash=document.pdf_blob_hash,
            simhash=document.simhash,
            pipeline_version=document.pipeline_version,
            created_at=document.created_at,
            enabled=document.enabled,
            chunk_count=document.chunk_count,
            warning_reason=ReplayFailureWarning.served(document.warning_reason),
            failure_reason=failure_reason,
            wait=wait,
            searchable=cls._document_searchable(document),
            metadata=metadata,
        )

    @staticmethod
    def _document_searchable(document: Document) -> bool:
        """Whether a document is actually retrievable now (honest, not just the 'enabled' intent).

        A document is only searchable when the user keeps it enabled AND it fully ingested AND it is
        not KNOWN to be empty. A failed/cancelled/in-flight run, or a completed run that produced 0
        chunks, is never searchable — the 'enabled' toggle alone would otherwise over-report it. A
        legacy row with an unknown (NULL) chunk count is not held against it.
        """
        # 1. Only a done+enabled document can be retrievable at all.
        if not document.enabled or document.status != DocumentStatus.DONE:
            return False

        # 2. A KNOWN zero-chunk run has nothing to retrieve; NULL (legacy/unknown) is not penalised.
        return document.chunk_count is None or document.chunk_count > 0

    # -------------------- pages --------------------
    @staticmethod
    def page(page: Page) -> PageInfo:
        """Map a page row to its explorer model."""
        return PageInfo(
            page_number=page.page_number,
            page_label=page.page_number + 1,
            width=page.width,
            height=page.height,
            is_scanned=page.is_scanned,
            language=page.language,
            render_blob_hash=page.render_blob_hash,
        )

    # -------------------- IR --------------------
    @classmethod
    def ir(cls, bundle: IRBundle) -> DocumentIRModel:
        """Map the full IR bundle (raw blocks + details + enrichments) to its response model."""
        return DocumentIRModel(
            blocks=[
                IRBlock(
                    id=block.id,
                    block_type=block.block_type,
                    page=block.page,
                    page_number=block.page + 1,
                    bbox=list(block.bbox),
                    reading_order=block.reading_order,
                    parent_id=block.parent_id,
                    level=block.level,
                    text=block.text,
                    is_boilerplate=block.is_boilerplate,
                    language=block.language,
                )
                for block in bundle.blocks
            ],
            tables=[
                IRTable(
                    block_id=table.block_id,
                    n_rows=table.n_rows,
                    n_cols=table.n_cols,
                    has_header=table.has_header,
                    cells=table.cells,
                    linearized_md=table.linearized_md,
                )
                for table in bundle.tables
            ],
            figures=[
                IRFigure(
                    block_id=figure.block_id,
                    crop_blob_hash=figure.crop_blob_hash,
                    caption_block_id=figure.caption_block_id,
                )
                for figure in bundle.figures
            ],
            enrichments=[
                IREnrichment(
                    id=str(enrichment.id),
                    block_id=enrichment.block_id,
                    kind=enrichment.kind,
                    text=enrichment.text,
                    data=enrichment.data,
                    status=enrichment.status,
                )
                for enrichment in bundle.enrichments
            ],
        )

    # -------------------- chunks --------------------
    @classmethod
    def chunk(
        cls,
        chunk: Chunk,
        block_ids: list[str],
        metadata: list[MetadataValue],
        page: int | None,
        include_geometry: bool = True,
    ) -> ChunkInfo:
        """
        Map a chunk row + its composition, metadata and resolved page to the explorer model.

        With ``include_geometry=False`` the geometry fields (``block_ids``, the 0-based ``page``) are
        left UNSET so an ``exclude_unset`` response drops them; ``page_number`` (to cite) stays.
        """
        geometry = {"block_ids": block_ids, "page": page} if include_geometry else {}
        return ChunkInfo(
            id=str(chunk.id),
            chunk_index=chunk.chunk_index,
            text=chunk.text,
            token_count=chunk.token_count,
            is_indexed=chunk.is_indexed,
            strategy=chunk.strategy,
            parent_id=str(chunk.parent_id) if chunk.parent_id is not None else None,
            metadata=metadata,
            role=chunk.role,
            enabled=cls._effective_enabled(chunk),
            heading_path=chunk.heading_path or [],
            page_number=None if page is None else page + 1,
            **geometry,
        )

    @classmethod
    def _effective_enabled(cls, chunk: Chunk) -> bool:
        """Resolve a chunk's effective searchability: the user override wins, else the role default."""
        return ChunkEnablement.effective(chunk.role, chunk.enabled_override, chunk.id)

    @staticmethod
    def served_sync_error(raw: str | None, principal: AuthPrincipal) -> str | None:
        """
        Serve a chunk toggle's search-store sync failure as the caller may see it.

        The raw text is the search store client's error (transport text, the server's response
        body): a read_technical caller keeps it minus its credentials, any other caller gets a fixed
        sentence and the request's correlation id (the facade logged the raw text under it).

        Args:
            raw (str | None): The facade's ``search_sync_error`` (None when the sync succeeded).
            principal (AuthPrincipal): The authenticated caller.

        Returns:
            str | None: The served text, None when there was no failure.
        """
        return FailureDisclosure.optional(
            raw, _SEARCH_SYNC_FAILED, principal, CorrelationContext.get()
        )

    @staticmethod
    def chunk_toggle(
        outcome: ChunkToggle,
        *,
        search_sync_pending: bool = False,
        search_sync_error: str | None = None,
    ) -> ChunkEnabledResult:
        """
        Map a facade toggle outcome to its response model (effective state + reindex flag).

        The search-store sync signal is passed only by the single-chunk route (where this result is
        the whole response); a bulk response carries it at the request level, so its nested per-chunk
        results keep the defaults.
        """
        return ChunkEnabledResult(
            chunk_id=str(outcome.chunk_id),
            enabled=outcome.enabled,
            reindex_required=outcome.reindex_required,
            search_sync_pending=search_sync_pending,
            search_sync_error=search_sync_error,
        )


__all__ = ["ExplorerHelpers"]
