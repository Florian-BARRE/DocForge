# ====== Code Summary ======
# RunIdRemap — the TWO id remaps of the persistence translation, owned here and nowhere else:
# pipeline block ids are parser-scoped strings that WOULD collide across documents → prefixed with the
# document UUID; pipeline chunk ids are ordinal strings → mapped to DETERMINISTIC UUID v5 point ids
# derived from (document_id, chunk_index), so a re-ingest of the same chunk upserts the SAME Qdrant point.

# ====== Standard Library Imports ======
import uuid

# The fixed namespace the deterministic chunk point ids (UUID v5) are minted under. A constant,
# private namespace keeps the (document_id, chunk_index) → point-id mapping stable across runs and
# processes without ever colliding with UUIDs minted for other purposes.
_POINT_ID_NAMESPACE = uuid.UUID("6f1e3d0a-8b2c-5e47-9a1f-2c7d4e6b8a90")


class RunIdRemap:
    """Static remap of a run's pipeline ids (blocks, chunks) into their persisted ids."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("RunIdRemap is a static-only class and cannot be instantiated.")

    @staticmethod
    def block_id(document_id: uuid.UUID, pipeline_id: str) -> str:
        """THE block-id remap: parser-scoped ids collide across documents — prefix with the doc."""
        return f"{document_id}:{pipeline_id}"

    @staticmethod
    def chunk_point_id(document_id: uuid.UUID, chunk_index: int) -> uuid.UUID:
        """THE chunk-id remap: a deterministic UUID v5 point id keyed on (document, chunk index).

        Deterministic (not random) so re-ingesting the same chunk mints the SAME Qdrant point id and
        the upsert overwrites in place — re-ingest is idempotent instead of orphaning the prior run's
        points.
        """
        return uuid.uuid5(_POINT_ID_NAMESPACE, f"{document_id}:{chunk_index}")


__all__ = ["RunIdRemap"]
