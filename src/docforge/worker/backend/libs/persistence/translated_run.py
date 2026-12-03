# ====== Code Summary ======
# TranslatedRun — everything the IngestionFacade persists for one run (payload rows, content-addressed
# S3 objects + blob registry rows, Qdrant points, the vector layout), and the content-addressing of a
# blob into it: sha256 key, one S3 object and one registry row per distinct content.

# ====== Standard Library Imports ======
import hashlib
from dataclasses import dataclass, field

# ====== Internal Project Imports ======
from shared_libs.public_models import VectorLayout
from shared_libs.services.db.facades import IngestionPayload
from shared_libs.services.db.postgresql.tables import Blob, BlobKind
from shared_libs.services.db.qdrant import QdrantPoint
from shared_libs.services.db.s3 import S3Object


@dataclass(slots=True)
class TranslatedRun:
    """Everything the facade persists for one run, ready to hand over."""

    payload: IngestionPayload
    objects: list[S3Object] = field(default_factory=list)
    blob_rows: list[Blob] = field(default_factory=list)
    points: list[QdrantPoint] = field(default_factory=list)
    dense_dim: int = 0
    # The embedder's config-derived vector layout (which content axes, sparse IDF) — the store schema.
    layout: VectorLayout = field(default_factory=VectorLayout)
    # O(1) content-hash dedup (was a linear scan of blob_rows per blob → O(blobs²)).
    seen_hashes: set[str] = field(default_factory=set)

    def register_blob(self, data: bytes, kind: BlobKind, mime: str) -> str:
        """Content-address one blob (sha256): S3 object + registry row, deduplicated by hash."""
        content_hash = hashlib.sha256(data).hexdigest()
        if content_hash not in self.seen_hashes:
            self.seen_hashes.add(content_hash)
            self.objects.append(S3Object(key=content_hash, data=data, content_type=mime))
            self.blob_rows.append(
                Blob(
                    content_hash=content_hash,
                    s3_key=content_hash,
                    mime_type=mime,
                    size_bytes=len(data),
                    kind=kind,
                )
            )
        return content_hash


__all__ = ["TranslatedRun"]
