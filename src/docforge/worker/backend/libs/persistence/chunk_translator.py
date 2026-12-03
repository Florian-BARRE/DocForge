# ====== Code Summary ======
# ChunkTranslator — the chunk side of the persistence translation: every chunk gets its deterministic
# UUID v5 (RunIdRemap, THE chunk remap), its composition rows, its generated metadata rows, and its
# vectors become a Qdrant point under that SAME UUID (chunk.id == point.id). Chunk text is stored
# ENRICHED ONLY (the embedded form): the raw pre-enrichment text is not stored and not recoverable.

# ====== Standard Library Imports ======
import uuid
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.public_models import (
    FieldOrigin,
    RunBundle,
    TextSanitizer,
    VectorLayout,
    role_default_enabled,
)
from shared_libs.services.db.postgresql.tables import (
    Chunk,
    ChunkBlock,
    ChunkMetadata,
    MetadataField,
)
from shared_libs.services.db.qdrant import QdrantPoint
from shared_libs.services.db.qdrant.vectors import (
    CHUNK_INDEX_KEY,
    DOCUMENT_ID_KEY,
    ENABLED_KEY,
    SparseVec,
    VectorNames,
)

# ====== Local Project Imports ======
from .run_id_remap import RunIdRemap
from .translated_run import TranslatedRun


class ChunkTranslator:
    """Static translation of a run's chunks and vectors into chunk rows and Qdrant points."""

    logger = loggerplusplus.bind(identifier="ChunkTranslator")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ChunkTranslator is a static-only class and cannot be instantiated.")

    @classmethod
    def translate(
        cls,
        out: TranslatedRun,
        document_id: uuid.UUID,
        bundle: RunBundle,
        schema: list[MetadataField],
        strategy: str,
        config_hash: str,
    ) -> None:
        """The chunk side: UUIDs minted (THE chunk remap), composition, metadata, points."""
        field_ids = {spec.field_name: spec.id for spec in schema}
        filterable = {spec.field_name for spec in schema if spec.filterable}
        # THE chunk remap: pipeline chunk ids are per-run ordinal strings → deterministic UUID v5
        # point ids keyed on (document_id, chunk_index). Re-ingesting the same chunk yields the SAME
        # point id, so the Qdrant upsert overwrites in place (the facade's post-upsert stale purge
        # still clears chunks a re-ingest dropped). chunk_index is the stable retrieval-unit identity
        # within a document; block ids are deliberately NOT in the key (parser-scoped, they can shift
        # between runs and would needlessly churn point ids), and document_id is already globally
        # unique so the collection id adds nothing.
        chunk_uuids: dict[str, uuid.UUID] = {
            chunk.chunk_id: RunIdRemap.chunk_point_id(document_id, chunk.ordinal)
            for chunk in bundle.chunks
        }
        # Index chunks by id once (was a linear `next(... )` scan per embedding item → O(chunks²)).
        chunk_by_id = {chunk.chunk_id: chunk for chunk in bundle.chunks}

        for chunk in bundle.chunks:
            chunk_uuid = chunk_uuids[chunk.chunk_id]
            # Stored ENRICHED ONLY (the embedded form: context prefix + assembled block content,
            # figures already folded in). The raw pre-enrichment chunk text is NOT stored and NOT
            # reliably recoverable from this row (see the Code Summary).
            out.payload.chunks.append(
                Chunk(
                    id=chunk_uuid,
                    document_id=document_id,
                    config_hash=config_hash,
                    chunk_index=chunk.ordinal,
                    strategy=strategy,
                    parent_id=None,
                    text=TextSanitizer.strip_nul(chunk.enriched_text),
                    token_count=chunk.token_count,
                    heading_path=TextSanitizer.strip_nul(chunk.heading_path) or None,
                    role=chunk.role.value,
                    simhash=None,
                    is_indexed=False,
                )
            )
            out.payload.composition.extend(
                ChunkBlock(
                    chunk_id=chunk_uuid,
                    block_id=RunIdRemap.block_id(document_id, block_id),
                    position=position,
                )
                for position, block_id in enumerate(chunk.block_ids)
            )
            for name, value in chunk.generated_meta.items():
                if name not in field_ids:
                    cls.logger.warning(
                        f"Generated chunk field '{name}' absent from schema — dropped"
                    )
                    continue
                out.payload.chunk_metadata.append(
                    ChunkMetadata(
                        chunk_id=chunk_uuid,
                        field_id=field_ids[name],
                        # THE prod-crash site: a metagen JSONB value (e.g. a list of strings) may
                        # carry a U+0000 leaked from the source text — PostgreSQL rejects it. Strip
                        # it recursively so the INSERT never raises UntranslatableCharacterError.
                        value=TextSanitizer.strip_nul(value),
                        origin=FieldOrigin.GENERATED,
                    )
                )

        # The vectors, chunk-linked through the SAME minted UUIDs (the point ids).
        # No embed stage → no points, dense_dim 0 — the task then skips Qdrant entirely.
        items = bundle.embeddings.items if bundle.embeddings else []
        for item in items:
            chunk_uuid = chunk_uuids.get(item.chunk_id)
            if chunk_uuid is None:
                cls.logger.warning(f"Vectors for unknown chunk '{item.chunk_id}' — dropped")
                continue
            source = chunk_by_id[item.chunk_id]
            payload: dict[str, Any] = {
                DOCUMENT_ID_KEY: str(document_id),
                CHUNK_INDEX_KEY: source.ordinal,
                # Lean filterable scalar the P5 search filter matches on. Sourced from the single
                # role policy (not hardcoded true) so it stays honest if the embed policy changes:
                # today only effective-enabled chunks are embedded, so every ingested point is true.
                ENABLED_KEY: role_default_enabled(source.role),
                **{
                    name: value
                    for name, value in source.generated_meta.items()
                    if name in filterable
                },
            }
            dense = {VectorNames.CONTENT_DENSE: item.dense} if item.dense else {}
            dense.update(
                {VectorNames.field_dense(name): vector for name, vector in item.fields.items()}
            )
            sparse = (
                {
                    VectorNames.CONTENT_SPARSE: SparseVec(
                        indices=item.sparse.indices, values=item.sparse.values
                    )
                }
                if item.sparse
                else {}
            )
            # The named per-field sparse vectors of the chunk's LEXICAL metadata fields, mirroring
            # the dense meta vectors above — written under meta_<slug>_bm25 (the read side routes a
            # lexical SearchTarget to exactly this name).
            sparse.update(
                {
                    VectorNames.field_sparse(name): SparseVec(
                        indices=vector.indices, values=vector.values
                    )
                    for name, vector in item.field_sparse.items()
                }
            )
            out.points.append(
                QdrantPoint(
                    point_id=str(chunk_uuid),
                    payload=payload,
                    dense=dense,
                    sparse=sparse,
                )
            )
        out.dense_dim = bundle.embeddings.dimension if bundle.embeddings else 0
        if bundle.embeddings is not None:
            out.layout = VectorLayout(
                dense=bundle.embeddings.dense_enabled,
                sparse=bundle.embeddings.sparse_enabled,
                sparse_idf=bundle.embeddings.sparse_idf,
            )


__all__ = ["ChunkTranslator"]
