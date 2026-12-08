# ====== Code Summary ======
# ReturnFieldsGate — the request-side gate of the ``metadata.<field>`` entries of ``return_fields``,
# shared by the two hit-returning reads of a collection (POST /search and POST /chunks/browse). A hit's
# metadata carries the document's FILTERABLE fields and, on request, the CHUNK-scope fields (generated
# per chunk): a name that is neither could only ever come back empty, so it is a 422 that lists the
# returnable names, never a silent {}. The chunk-scope names it resolves are read for the hit page in
# one query by the read port.

# ====== Standard Library Imports ======
from collections.abc import Sequence

# ====== Third-Party Library Imports ======
from fastapi import HTTPException

# ====== Internal Project Imports ======
from shared_libs.public_models import FieldScope
from shared_libs.services.db.postgresql.tables import MetadataField

# ====== Local Project Imports ======
from ...libs.search import HitProjection


class ReturnFieldsGate:
    """Static 422 gate resolving a projection's ``metadata.<field>`` keys against the schema."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ReturnFieldsGate is a static-only class and cannot be instantiated.")

    @staticmethod
    def scope(
        projection: HitProjection | None, schema: Sequence[MetadataField]
    ) -> HitProjection | None:
        """
        Check the requested metadata keys and mark the chunk-scope ones for hydration.

        Args:
            projection (HitProjection | None): The request's projection (None = the full hit).
            schema (Sequence[MetadataField]): The collection's metadata schema.

        Returns:
            HitProjection | None: The projection carrying its chunk-scope keys (unchanged when no
                single metadata key was requested).

        Raises:
            HTTPException: 422 naming the unknown keys and the returnable ones.
        """
        # 1. Nothing to resolve: the full hit, or no metadata.<field> entry.
        if projection is None or projection.metadata_keys is None:
            return projection

        # 2. The returnable names: filterable document-scope fields + every chunk-scope field.
        document_keys = sorted(
            field.field_name
            for field in schema
            if field.scope == FieldScope.DOCUMENT and field.filterable
        )
        chunk_keys = sorted(field.field_name for field in schema if field.scope == FieldScope.CHUNK)
        scoped, unknown = projection.scoped(document_keys, chunk_keys)
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Unknown return_fields metadata key(s) {unknown} — returnable: filterable "
                    f"document fields {document_keys} and chunk fields {chunk_keys}."
                ),
            )
        return scoped


__all__ = ["ReturnFieldsGate"]
