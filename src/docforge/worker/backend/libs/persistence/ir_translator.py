# ====== Code Summary ======
# IrTranslator — the IR side of the persistence translation: every IR block becomes a Block row under
# its remapped id (RunIdRemap), with its table detail, its figure (crop content-addressed into the run)
# and one BlockEnrichment row per enrichment the figure genuinely received (never a fabricated one).

# ====== Standard Library Imports ======
import uuid

# ====== Internal Project Imports ======
from shared_libs.public_models import (
    BlockType,
    FigureEnrichment,
    FigureKind,
    RunBundle,
    TextSanitizer,
)
from shared_libs.services.db.postgresql.tables import (
    BlobKind,
    Block,
    BlockEnrichment,
    BlockFigure,
    BlockTable,
    EnrichmentKind,
    EnrichmentStatus,
)

# ====== Local Project Imports ======
from .run_id_remap import RunIdRemap
from .translated_run import TranslatedRun


class IrTranslator:
    """Static translation of a run's IR into block, table, figure and enrichment rows."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("IrTranslator is a static-only class and cannot be instantiated.")

    @classmethod
    def translate(cls, out: TranslatedRun, document_id: uuid.UUID, bundle: RunBundle) -> None:
        """The IR side: blocks (ids remapped), tables, figures (+ crops), enrichment rows."""
        for block in sorted(bundle.ir.blocks, key=lambda item: item.reading_order):
            block_id = RunIdRemap.block_id(document_id, block.id)
            out.payload.blocks.append(
                Block(
                    id=block_id,
                    document_id=document_id,
                    block_type=block.block_type.value,
                    page=block.provenance.page,
                    bbox=list(block.provenance.bbox),
                    reading_order=block.reading_order,
                    column_index=0,
                    parent_id=RunIdRemap.block_id(document_id, block.parent_id)
                    if block.parent_id
                    else None,
                    level=block.level,
                    text=TextSanitizer.strip_nul(block.text),
                    is_boilerplate=block.block_type == BlockType.HEADER_FOOTER,
                    language=TextSanitizer.strip_nul(block.language),
                    confidence=None,
                )
            )
            if block.table is not None:
                out.payload.block_tables.append(
                    BlockTable(
                        block_id=block_id,
                        n_rows=block.table.n_rows,
                        n_cols=block.table.n_cols,
                        has_header=block.table.has_header,
                        cells=TextSanitizer.strip_nul(block.table.cells),
                        linearized_md=None,
                    )
                )
            if block.figure is not None:
                crop_hash = (
                    out.register_blob(block.figure.crop, BlobKind.FIGURE_CROP, "image/png")
                    if block.figure.crop
                    else None
                )
                out.payload.block_figures.append(
                    BlockFigure(block_id=block_id, crop_blob_hash=crop_hash, caption_block_id=None)
                )
                cls._append_figure_enrichments(out, block_id, block.figure)

    @staticmethod
    def _figure_was_classified(figure: FigureEnrichment) -> bool:
        """Whether a classifier genuinely ran on this figure (never assume from the placeholder).

        ``FigureEnrichment.kind`` defaults to PHOTO as a parse-time PLACEHOLDER, so a filled ``kind``
        alone does NOT prove classification happened — a figure the enrich stage never touched still
        reads as PHOTO. A classify result is only provable when the figure carries evidence of
        having gone through enrich: a non-placeholder ``kind`` (the classifier stamped something
        other than the default), or any downstream enrichment slot (OCR/VLM/chart-to-data all run
        AFTER classify, so their presence implies it ran). Absent any evidence, no CLASSIFY row is
        written rather than fabricating a "photo" classification that never happened.
        """
        return (
            figure.kind != FigureKind.PHOTO
            or figure.ocr_text is not None
            or figure.description is not None
            or figure.data_table is not None
        )

    @classmethod
    def _append_figure_enrichments(
        cls, out: TranslatedRun, block_id: str, figure: FigureEnrichment
    ) -> None:
        """One BlockEnrichment row per enrichment a figure genuinely received.

        CLASSIFY is emitted ONLY when a classifier provably ran (see ``_figure_was_classified``);
        OCR/VLM/CHART_TO_DATA rows are emitted only for a filled slot — so a row is never fabricated
        for an enrichment that did not happen.
        """
        # 1. The classification row — honest: written only when a classifier genuinely ran.
        if cls._figure_was_classified(figure):
            out.payload.enrichments.append(
                BlockEnrichment(
                    block_id=block_id,
                    kind=EnrichmentKind.CLASSIFY,
                    text=TextSanitizer.strip_nul(figure.kind.value),
                    data=None,
                    status=EnrichmentStatus.OK,
                )
            )
        # 2. One row per filled meaning slot — the figure's OCR text, description and chart data.
        slots = (
            (EnrichmentKind.OCR, figure.ocr_text, None),
            (EnrichmentKind.VLM, figure.description, None),
            (EnrichmentKind.CHART_TO_DATA, None, figure.data_table),
        )
        for kind, text, data in slots:
            if text is None and data is None:
                continue
            out.payload.enrichments.append(
                BlockEnrichment(
                    block_id=block_id,
                    kind=kind,
                    text=TextSanitizer.strip_nul(text),
                    data=TextSanitizer.strip_nul(data),
                    status=EnrichmentStatus.OK,
                )
            )


__all__ = ["IrTranslator"]
