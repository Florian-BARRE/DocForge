# ====== Code Summary ======
# Pydantic models for the collections router — the contract the UI creates and edits:
# identity + limits, the FULL metadata schema (declared up front: named vectors cannot be
# added to Qdrant later), and the two config blobs (pipeline graph + search). The storage
# footprint models live in models_storage.py, the dry-run preview models in models_preview.py
# and the trace-purge result in models_maintenance.py.

# ====== Standard Library Imports ======
from datetime import datetime
from typing import Any, Literal

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, ConfigDict, Field, model_validator

# ====== Local Project Imports ======
from ...libs.estimate import EstimateOverrides
from ...libs.health import CollectionHealthSummary
from ...libs.schema_ops import FieldOp, FieldSpecModel, SchemaDiff

# Shared description of the display-title setting, reused by the read model and both write requests.
_TITLE_FIELD_DESCRIPTION = (
    "Name of a DOCUMENT-scope metadata field whose value is shown as each document's display title "
    "(search hits, document lists). null = use the parser-derived title. When the named field is "
    "unset or blank on a document, that document falls back to its parsed title."
)


class CollectionModel(BaseModel):
    """One collection — the full contract the UI displays and edits."""

    id: str = Field(description="The collection's UUID.")
    name: str = Field(description="Unique human name.")
    supported_formats: list[str] = Field(description="Accepted upload extensions (e.g. pdf).")
    tags: list[str] = Field(
        default_factory=list,
        description="Free-form labels for grouping/filtering collections in the UI ([] = untagged).",
    )
    max_file_size_bytes: int = Field(description="Upload size ceiling, bytes.")
    job_timeout_seconds: float | None = Field(
        default=None,
        gt=0,
        description=(
            "Per-collection whole-ingest-job wall-clock job timeout, seconds. None = inherit the "
            "worker's global WORKER_JOB_TIMEOUT_SECONDS default. At most the deployment's "
            "WORKER_JOB_TIMEOUT_MAX_SECONDS (422 above it)."
        ),
    )
    trace_verbosity: Literal["shape", "full"] = Field(
        default="shape",
        description=(
            "Execution-trace capture level for this collection's ingest runs: 'shape' (default) "
            "keeps only the cheap inline shape summary of each node's input/output; 'full' also "
            "stores the raw payload in the object store (clamped by the operator ceiling "
            "WORKER_TRACE_MAX_VERBOSITY)."
        ),
    )
    needs_reindex: bool = Field(description="True when a config change requires reindexing.")
    missing_vectors: list[str] | None = Field(
        default=None,
        description="Named Qdrant vectors (meta_<slug>_dense / meta_<slug>_bm25) the schema's "
        "semantic/lexical fields need but the vector store does not declare — those fields are not "
        "searchable until the collection's index is rebuilt (a reingest cannot add them). Computed "
        "on the single-collection read and the PATCH response ([] = aligned or never ingested); "
        "null on the fleet list, which never reads the vector store.",
    )
    aliases: list[str] | None = Field(
        default=None,
        description="The collection aliases pointing at this collection (each usable in place of the "
        "UUID in every collection route and as an 'alias:<name>' key scope). Computed on the "
        "single-collection read (GET /collections/{id}); null on the other payloads.",
    )
    created_at: datetime | None = Field(default=None, description="Creation timestamp.")
    pipeline: dict[str, Any] | None = Field(
        description="The ingestion pipeline blob (the graph); null when the calling key lacks the "
        "read_technical capability (withheld, not refused)."
    )
    search: dict[str, Any] | None = Field(
        description="The search pipeline graph blob ({} = use the stock default); null when the "
        "calling key lacks the read_technical capability (withheld, not refused)."
    )
    fields: list[FieldSpecModel] = Field(default_factory=list, description="The metadata schema.")
    title_field: str | None = Field(default=None, description=_TITLE_FIELD_DESCRIPTION)
    estimate_overrides: EstimateOverrides | None = Field(
        default=None,
        description="Per-collection PARTIAL cost-estimate overrides (rates/assumptions); null = "
        "use the global defaults.",
    )


class CollectionListItem(CollectionModel):
    """
    One fleet-list row: the full collection contract PLUS its server-computed health summary.

    The list endpoint attaches ``health``: fresh doc/chunk counts and last ingest, the structural
    verdict, and the last probe RECORDED for the collection's current blobs (``probe``, null when there
    is none) with its date — the list itself never probes a provider.
    """

    health: CollectionHealthSummary = Field(
        description="The collection's structural verdict, its last recorded probe (outcome + date; "
        "null when never probed) and index/doc stats."
    )


class CollectionContractModel(BaseModel):
    """
    The editable IDENTITY + LIMITS contract of a collection — the scalar/enum fields ONLY.

    This is the ONE source of truth for the identity/limits shape: ``CreateCollectionRequest``
    composes it (so the request and the schema can never drift), and its ``model_json_schema()``
    is served on the discovery surface so a schema-driven UI renders the form with zero hardcoded
    field knowledge — exactly like a node's ``config_schema``. It deliberately excludes ``fields``
    (the metadata schema) and the ``pipeline`` / ``search`` graph blobs, which have their own
    dedicated editors — the ``fields[]`` vocabulary is still discoverable via ``field_schema`` on
    the same ``CollectionContractSchemaResponse``.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Unique human name.")
    supported_formats: list[str] = Field(description="Accepted upload extensions (e.g. pdf).")
    max_file_size_bytes: int = Field(description="Upload size ceiling, bytes.")
    job_timeout_seconds: float | None = Field(
        default=None,
        gt=0,
        description=(
            "Per-collection whole-ingest-job wall-clock job timeout, seconds. None (default) = inherit "
            "the worker's global WORKER_JOB_TIMEOUT_SECONDS. At most the deployment's "
            "WORKER_JOB_TIMEOUT_MAX_SECONDS (422 above it)."
        ),
    )
    trace_verbosity: Literal["shape", "full"] = Field(
        default="shape",
        description=(
            "Execution-trace capture level: 'shape' (default) keeps only the cheap inline shape "
            "summary of each node's input/output; 'full' also stores the raw payload in the object "
            "store (opt-in, clamped by the operator ceiling WORKER_TRACE_MAX_VERBOSITY)."
        ),
    )
    preset: Literal["standard", "light", "ocr_scan", "high_precision", "albert"] | None = Field(
        default=None,
        description=(
            "Stock INGESTION-blob selector used ONLY when ``pipeline`` is omitted. 'standard' (the "
            "default full pipeline), 'light' (a fast, local, free core — no figure enrich, "
            "contextualise or metagen), 'ocr_scan' (a local OCR pass for scanned/image documents), "
            "'high_precision' (finer chunks for sharper hybrid retrieval) or 'albert' (figure "
            "enrichment and metadata generation on Albert API's model aliases, quota-aware; set the "
            "key before ingesting). Every other preset keeps provider-hosted stages off. Discover "
            "the full list (label + rationale) via GET /pipelines/ingest → presets. An explicit "
            "``pipeline`` always wins over this."
        ),
    )
    search_preset: Literal["hybrid", "hybrid_rerank", "dense_only"] | None = Field(
        default=None,
        description=(
            "Stock SEARCH-blob selector applied at creation. 'hybrid' (the default dense+sparse "
            "fusion), 'hybrid_rerank' (hybrid then a cross-encoder rerank) or 'dense_only' (pure "
            "semantic retrieval). Omitted → the stock hybrid default (stored as {}). Discover the "
            "full list (label + rationale) via GET /pipelines/search → presets."
        ),
    )


class CreateCollectionRequest(CollectionContractModel):
    """Create a collection from A to Z — the identity/limits contract, schema and (optionally) its pipeline."""

    tags: list[str] | None = Field(
        default=None,
        description="Free-form labels for grouping/filtering ([] / omitted = created untagged).",
    )
    fields: list[FieldSpecModel] = Field(
        default_factory=list,
        description="The FULL schema, declared up front (vector space is fixed at creation).",
    )
    pipeline: dict[str, Any] | None = Field(
        default=None,
        description="The pipeline blob; omitted → the stock blob selected by ``preset``.",
    )
    title_field: str | None = Field(
        default=None,
        description=_TITLE_FIELD_DESCRIPTION
        + " Must name a document-scope field declared in ``fields`` (else 422).",
    )


class UpdateCollectionRequest(BaseModel):
    """
    Patch any part of the collection — identity/limits, metadata schema, config blobs.

    Schema updates are applied by DIFF (existing values survive untouched fields); a change
    to the SEARCHABLE surface flips needs_reindex. Config changes append immutable versions.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="New unique name.")
    supported_formats: list[str] | None = Field(
        default=None, description="New accepted upload extensions."
    )
    tags: list[str] | None = Field(
        default=None,
        description="Replace the collection's labels wholesale ([] clears them); omitted = leave "
        "unchanged.",
    )
    max_file_size_bytes: int | None = Field(default=None, description="New size ceiling, bytes.")
    job_timeout_seconds: float | None = Field(
        default=None,
        gt=0,
        description=(
            "New per-collection whole-ingest-job wall-clock job timeout, seconds. Omitted = leave the "
            "current value unchanged; a set value overrides the global WORKER_JOB_TIMEOUT_SECONDS. "
            "At most the deployment's WORKER_JOB_TIMEOUT_MAX_SECONDS (422 above it, dry_run too)."
        ),
    )
    trace_verbosity: Literal["shape", "full"] | None = Field(
        default=None,
        description=(
            "New execution-trace capture level ('shape' or 'full'). Omitted = leave the current "
            "value unchanged. 'full' is clamped by the operator ceiling WORKER_TRACE_MAX_VERBOSITY."
        ),
    )
    fields: list[FieldSpecModel] | None = Field(
        default=None,
        description="LEGACY full TARGET schema (diffed by field name; omitted fields are REMOVED with "
        "their values, a changed name is a remove + add). Prefer field_ops. Mutually exclusive with "
        "field_ops.",
    )
    field_ops: list[FieldOp] | None = Field(
        default=None,
        description="Explicit schema operations applied in order: add (full field), update (partial "
        "changes), remove (deletes the field's values), rename (keeps the values; a title_field "
        "pointing at it follows). Mutually exclusive with fields.",
    )
    dry_run: bool = Field(
        default=False,
        description="Validate and compute schema_diff only — nothing is written (no Postgres, no "
        "Qdrant, no config version). The response body is the UNCHANGED stored collection.",
    )
    pipeline: dict[str, Any] | None = Field(
        default=None, description="New pipeline blob (validated before being stored)."
    )
    search: dict[str, Any] | None = Field(
        default=None,
        description="New search pipeline graph blob ({} = stock default; validated before storage).",
    )
    estimate_overrides: EstimateOverrides | None = Field(
        default=None,
        description="Partial cost-estimate overrides. Omitted = leave unchanged; explicit null = "
        "clear back to the global defaults; a value replaces the stored overrides.",
    )
    title_field: str | None = Field(
        default=None,
        description=_TITLE_FIELD_DESCRIPTION
        + " Omitted = leave unchanged; explicit null = clear; a name must be a document-scope field "
        "of the (post-PATCH) schema, else 422. A schema PATCH that removes the current title field "
        "(or moves it to chunk scope) clears it automatically.",
    )
    note: str | None = Field(default=None, description="Version note shown in the history.")

    @model_validator(mode="after")
    def _one_schema_surface(self) -> "UpdateCollectionRequest":
        """Reject a body carrying both schema surfaces (their removal semantics conflict)."""
        if self.fields is not None and self.field_ops is not None:
            raise ValueError("'fields' and 'field_ops' are mutually exclusive — send one of them.")
        return self


class UpdateCollectionResponse(CollectionModel):
    """The PATCH result: the collection (unchanged under dry_run) plus its schema diff."""

    schema_diff: SchemaDiff = Field(
        description="The metadata-schema change applied (or previewed under dry_run); empty lists "
        "when the PATCH did not touch the schema."
    )
    dry_run: bool = Field(description="True when nothing was written (preview only).")


class CollectionContractSchemaResponse(BaseModel):
    """
    The full DISCOVERABLE vocabulary of a collection contract — no value has to be guessed.

    Mirrors a node's ``config_schema`` face: ``config_schema`` is the raw
    ``CollectionContractModel.model_json_schema()`` the frontend hands to its existing
    ``SchemaForm`` unchanged, so a new scalar contract field auto-surfaces in the UI with zero
    frontend change. Beyond that identity/limits form, a purely-HTTP client (e.g. the MCP, which
    cannot introspect the server's domain models) also needs the vocabulary the scalar schema does
    NOT carry: the ``field_type``/``origin``/``scope`` enums of a metadata field, and the set of
    accepted ``supported_formats`` tokens. Both are served here, straight from the canonical server
    source, so an LLM never invents ``"str"`` or ``"pdf"`` and only learns it was wrong at a 422.

    Attributes:
        config_schema (dict[str, Any]): JSON Schema of the editable identity/limits contract.
        field_schema (dict[str, Any]): JSON Schema of one metadata ``FieldSpec`` (carries the
            ``field_type``/``origin``/``scope`` enums in its ``$defs``) — the vocabulary of the
            ``fields[]`` the scalar contract deliberately omits.
        supported_format_tokens (list[str]): Every upload format token a collection may declare in
            ``supported_formats`` (e.g. ``"pdf"``, ``"docx"``, ``"md"``), from the pipeline's own
            content-detection table.
    """

    config_schema: dict[str, Any] = Field(
        description="JSON Schema of the collection identity/limits contract (drives the UI form)."
    )
    field_schema: dict[str, Any] = Field(
        description="JSON Schema of one metadata FieldSpec — carries the field_type/origin/scope "
        "enums the identity/limits contract omits."
    )
    supported_format_tokens: list[str] = Field(
        description="Every upload format token a collection may declare in supported_formats "
        "(e.g. 'pdf', 'docx', 'md')."
    )


__all__ = [
    "FieldSpecModel",
    "CollectionModel",
    "CollectionListItem",
    "CollectionContractModel",
    "CollectionContractSchemaResponse",
    "CreateCollectionRequest",
    "UpdateCollectionRequest",
    "UpdateCollectionResponse",
]
