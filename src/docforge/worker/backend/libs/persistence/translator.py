# ====== Code Summary ======
# RunTranslator — the persistence heart: turns the pipeline's RunBundle into exactly what the
# IngestionFacade persists (payload rows, content-addressed S3 objects + blob registry rows,
# Qdrant points). It owns the document facts, the pages (their scan signal and the document's
# source kind) and the document-scope metadata; the IR rows come from IrTranslator, the chunk rows
# and the points from ChunkTranslator, and the two id remaps (block ids prefixed with the document
# UUID, chunk ids mapped to deterministic UUID v5 point ids) live in RunIdRemap and nowhere else.
# Chunk text is stored ENRICHED ONLY (the embedded form: the accumulated context prefix over the
# assembled block content, figures already contributing their OCR/VLM text). The RAW,
# pre-enrichment chunk text is NOT stored and NOT reliably recoverable — stripping the context
# prefix yields the enriched assembly (which already folds in figure OCR/VLM text), and re-joining
# block.text via chunk_block loses the figure contributions and the chunker's exact assembly.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.public_models import (
    FieldOrigin,
    FigureKind,
    PageRender,
    RunBundle,
    TextSanitizer,
    first_heading,
)
from shared_libs.services.db.facades import IngestionPayload
from shared_libs.services.db.postgresql.tables import (
    BlobKind,
    DocumentMetadata,
    MetadataField,
    Page,
    SourceKind,
)

# ====== Local Project Imports ======
from .chunk_translator import ChunkTranslator
from .ir_translator import IrTranslator
from .translated_run import TranslatedRun


class RunTranslator:
    """Static translation of a RunBundle into the facade's persistence inputs."""

    logger = loggerplusplus.bind(identifier="RunTranslator")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("RunTranslator is a static-only class and cannot be instantiated.")

    @staticmethod
    def __scanned_pages(bundle: RunBundle) -> set[int]:
        """The 0-indexed pages carrying a scanned-text region, from the enrich classification.

        PIPELINE.md decides scan-ness at the IR-block grain: a figure classified SCANNED_TEXT is a
        scanned region (text rendered as an image). A page holding one is a scanned page. This is the
        only scan signal the run surfaces — a page docling OCR'd into native-looking text blocks
        carries none, so it reads as not-scanned (the honest floor: under-report, never fabricate).
        """
        return {
            block.provenance.page
            for block in bundle.ir.figure_blocks
            if block.figure is not None and block.figure.kind == FigureKind.SCANNED_TEXT
        }

    @staticmethod
    def __source_kind(page_renders: list[PageRender], scanned_pages: set[int]) -> SourceKind | None:
        """Aggregate the per-page scan signal into the document's acquisition kind.

        Returns None when there are no rendered pages to reason about, so the facade leaves the
        admission-time provisional value untouched instead of asserting a kind the run cannot support.
        A rendered page counts as scanned when it is in ``scanned_pages``.
        """
        # 1. No pages to reason about — do not overwrite the provisional admission value.
        if not page_renders:
            return None
        # 2. Count how many rendered pages carry a scanned-text region.
        scanned_count = sum(1 for render in page_renders if render.page_number in scanned_pages)
        # 3. All / none / some → SCANNED / DIGITAL_BORN / MIXED.
        if scanned_count == 0:
            return SourceKind.DIGITAL_BORN
        if scanned_count == len(page_renders):
            return SourceKind.SCANNED
        return SourceKind.MIXED

    @classmethod
    def translate(
        cls,
        document_id: uuid.UUID,
        bundle: RunBundle,
        schema: list[MetadataField],
        strategy: str,
        config_hash: str,
    ) -> TranslatedRun:
        """
        Translate one run's delivery into the facade's persistence inputs.

        Args:
            document_id (uuid.UUID): The admitted document (the id everything is remapped to).
            bundle (RunBundle): The pipeline's delivery.
            schema (list[MetadataField]): The collection's field rows (name → field_id).
            strategy (str): The chunking strategy recorded on every chunk row.
            config_hash (str): The pipeline-config hash recorded on every chunk row.

        Returns:
            TranslatedRun: payload + S3 objects + blob rows + Qdrant points + dense dim.
        """
        out = TranslatedRun(payload=IngestionPayload())

        # 1. Document facts + the canonical PDF blob. The title falls back to the document's first
        #    top-level heading when the parser extracted none (the HTML->PDF path loses <title>), so
        #    a search hit and the explorer surface a human label, not an empty string.
        # Title/language are NUL-stripped at the edge too — a NUL can reach here from a source the
        # parse-node IR sanitizer never saw (a stored stale IR blob, or metagen/enrich output).
        out.payload.title = TextSanitizer.strip_nul(
            bundle.ir.title or first_heading(bundle.ir) or None
        )
        out.payload.language = TextSanitizer.strip_nul(bundle.ir.language)
        # A natively-parsed html/md carries no parser PDF (page_count 0), yet its view-only preview
        # yields page renders — fall back to their count so page_count > 0 and the viewer is honest.
        page_renders = bundle.pages.pages if bundle.pages else []
        out.payload.page_count = bundle.ingest.page_count or len(page_renders)
        # The viewable PDF is whichever exists: the canonical parser PDF, else the view-only preview
        # (html/md) — so GET /documents/{id} always exposes a PDF when one could be rendered.
        pdf_bytes = bundle.ingest.pdf_content or bundle.ingest.preview_pdf
        if pdf_bytes:
            out.payload.pdf_blob_hash = out.register_blob(
                pdf_bytes, BlobKind.CANONICAL_PDF, "application/pdf"
            )

        # 2. Pages + their renders (absent render stage → no page rows, nothing else changes).
        #    is_scanned/source_kind are DERIVED from the enrich classification (PIPELINE.md: no scan
        #    flag upstream — scan-ness is decided at the IR-block grain by enrich). A page carrying a
        #    figure classified SCANNED_TEXT is a scanned page; source_kind aggregates that per page.
        scanned_pages = cls.__scanned_pages(bundle)
        for render in page_renders:
            render_hash = out.register_blob(render.image, BlobKind.PAGE_RENDER, "image/png")
            out.payload.pages.append(
                Page(
                    document_id=document_id,
                    page_number=render.page_number,
                    width=float(render.width),
                    height=float(render.height),
                    is_scanned=render.page_number in scanned_pages,
                    language=None,
                    render_blob_hash=render_hash,
                )
            )
        # The acquisition-routing fact, derived from the per-page scan signal above (None when there
        # are no rendered pages to reason about → the admission-time provisional value is left as-is).
        out.payload.source_kind = cls.__source_kind(page_renders, scanned_pages)
        # simhash (document + chunk near-dup signature) is left NULL: no ingestion node computes one,
        # so the run carries no signal — honestly defaulted rather than hardcoded, until a near-dup
        # stage lands and writes it here.

        # 3. Document-scope generated metadata (field ids resolved from the schema).
        field_ids = {spec.field_name: spec.id for spec in schema}
        doc_values = bundle.document_meta.values if bundle.document_meta else {}
        for name, value in doc_values.items():
            if name not in field_ids:
                cls.logger.warning(
                    f"Generated document field '{name}' absent from schema — dropped"
                )
                continue
            out.payload.document_metadata.append(
                DocumentMetadata(
                    document_id=document_id,
                    field_id=field_ids[name],
                    value=TextSanitizer.strip_nul(value),
                    origin=FieldOrigin.GENERATED,
                )
            )

        # 4. The IR (block-id remap) and the chunks (UUID minting + points).
        IrTranslator.translate(out, document_id, bundle)
        ChunkTranslator.translate(out, document_id, bundle, schema, strategy, config_hash)
        cls.logger.info(
            f"Translated run for {document_id}: {len(out.payload.blocks)} blocks, "
            f"{len(out.payload.chunks)} chunks, {len(out.objects)} blobs, {len(out.points)} points"
        )
        return out


__all__ = ["RunTranslator"]
