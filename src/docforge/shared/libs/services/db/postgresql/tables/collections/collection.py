# ====== Code Summary ======
# The `collection` table — a collection's contract, kept lean: its name, the document formats it
# accepts, the per-file size cap, the reindex flag, its two graph blobs (the ingestion pipeline graph
# and the search pipeline graph) and the last health probe of those blobs. Everything else the audit
# needs (embedding model, versioning) is derived from, or lives inside, the pipeline config — not
# duplicated as columns.

# ====== Third-Party Library Imports ======
from sqlalchemy import Boolean, Float, Integer, String, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

# ====== Local Project Imports ======
from ..base import Base, TimestampedMixin, UUIDPrimaryKey


class Collection(Base, UUIDPrimaryKey, TimestampedMixin):
    """A collection and its ingestion contract."""

    __tablename__ = "collection"

    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    supported_formats: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False)
    # Free-form, user-facing labels for grouping and filtering collections in the UI (e.g. "demo",
    # "imported", "custom"). Mirrors ``supported_formats`` as a non-null ``ARRAY(String)``; an empty
    # array (the default) means "untagged" — the column is never NULL, keeping reads a plain list.
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::varchar[]"), default=list
    )
    max_file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    # Per-collection override of the whole-ingest-job wall-clock job timeout, in seconds. NULL = fall back
    # to the worker's global WORKER_JOB_TIMEOUT_SECONDS; a set value caps this collection's jobs.
    job_timeout_seconds: Mapped[float | None] = mapped_column(
        Float, nullable=True, server_default=None
    )
    # Per-collection execution-trace verbosity: "shape" (default) captures only the cheap inline
    # shape summary of each node's input/output; "full" additionally stores the raw payload in the
    # object store (opt-in, clamped by the operator ceiling WORKER_TRACE_MAX_VERBOSITY). Non-null with
    # a "shape" server default so every row (legacy included) reads a concrete level, never NULL.
    trace_verbosity: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'shape'"), default="shape"
    )
    # Per-collection PARTIAL override of the cost-estimate inputs. NULL = use the global defaults
    # (hardcoded RateTable in nodes/openai_compat/pricing.py + EstimateAssumptions in
    # ingest/estimate/models.py). A set value is a partial dict merged over those defaults, shape:
    # {"rates": {"models": {...}, "embed": {...}, "ocr": {...}}, "assumptions": {"tokens_per_page": ...}}.
    estimate_overrides: Mapped[dict | None] = mapped_column(
        JSONB, nullable=True, server_default=None
    )
    # DERIVED at every config write, never sticky: True only when this collection has an indexed
    # baseline AND its current reindex-relevant config drifted from it (see indexed_signature).
    needs_reindex: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The CollectionIndexSignature of the config the currently-indexed vectors were produced under —
    # the baseline needs_reindex is derived against. NULL = never indexed (nothing stale to reindex).
    # Advanced at the worker's ingestion edge on every successful embed; a config write recomputes
    # needs_reindex = (indexed_signature IS NOT NULL AND current_signature != indexed_signature).
    indexed_signature: Mapped[str | None] = mapped_column(
        String(64), nullable=True, server_default=None
    )
    # The EMBED-SPACE-only fingerprint of the indexed baseline (CollectionIndexSignature.embed_signature),
    # stamped alongside indexed_signature. A rebuild_index copies the content vectors, so it may clear
    # needs_reindex only when this still matches the current embed space. NULL = unknown (indexed
    # before the column existed, or imported) → a rebuild never clears the flag on it.
    indexed_embed_signature: Mapped[str | None] = mapped_column(
        String(64), nullable=True, server_default=None
    )
    # Name of the document-scope metadata field whose value is the document's display title. NULL =
    # not set. A SOFT reference to metadata_field.field_name (same String(255) width), deliberately
    # without a FK: it is validated in the API layer so a field rename/delete never cascade-breaks
    # the collection row.
    title_field: Mapped[str | None] = mapped_column(String(255), nullable=True, server_default=None)
    pipeline: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict
    )  # ingestion graph blob
    # A SEARCH GRAPH BLOB (a serialized search-pipeline topology); {} = use the stock default.
    search: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # The LAST provider-reachability probe of this collection's blobs, recorded by the app after each
    # blob write and each on-demand health check: {"outcome", "checked_at", "blob_hash"} — an outcome
    # category, a time and a fingerprint of the probed blobs, never a provider message or an address.
    # NULL = never probed. A fingerprint that no longer matches the stored blobs means "not checked".
    health_probe: Mapped[dict | None] = mapped_column(JSONB, nullable=True, server_default=None)
    # created_at + updated_at come from TimestampedMixin


__all__ = ["Collection"]
