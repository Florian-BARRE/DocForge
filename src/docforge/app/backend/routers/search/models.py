# ====== Code Summary ======
# Pydantic request models for the search router — the query in: the fields and modalities to
# search, the filters, the projection and the ranking knobs. The ranked, hydrated hits out live
# in models_response.py and the search-runtime health summary in models_health.py.

# ====== Standard Library Imports ======
from typing import Any, Literal

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# The 422 message for a missing/blank query — a query-less listing is the browse endpoint's job.
_BLANK_QUERY_MESSAGE = (
    "query must not be blank — use POST /collections/{id}/chunks/browse to list chunks by filter "
    "without a query"
)


class SearchTargetModel(BaseModel):
    """
    One field to search and the modalities to search it on (the client-facing SearchTarget mirror).

    Attributes:
        field (str): The field to search — ``"content"`` (the chunk body) or a metadata field name.
        semantic (bool): Query the field's dense vector (semantic similarity).
        lexical (bool): Query the field's sparse BM25 vector (lexical match).
    """

    model_config = ConfigDict(extra="forbid")

    field: str = Field(
        default="content",
        min_length=1,
        description="Field to search — 'content' (chunk body) or a metadata field name.",
    )
    semantic: bool = Field(
        default=False, description="Query the field's dense vector (semantic similarity)."
    )
    lexical: bool = Field(
        default=False, description="Query the field's sparse BM25 vector (lexical match)."
    )


class SearchRequest(BaseModel):
    """
    A hybrid search over one collection.

    Attributes:
        query (str): The natural-language query, embedded with the collection's own embedder.
        limit (int): Number of fused results to return.
        filters (dict | None): Constraints on the collection's FILTERABLE fields — a scalar becomes
            an equality match, a list becomes a set-membership (any-of) match, and a mapping of range
            bounds (``gte``/``gt``/``lte``/``lt``) becomes a numeric or datetime range (e.g.
            ``{"published": {"gte": "2024-01-01", "lte": "2024-12-31"}}`` or ``{"pages": {"gt": 10}}``).
            A range on a non-range-typed (keyword/bool) field, or a malformed range, is rejected 422.
            String / enum / keyword_list values match case-insensitively (resolved to the stored
            spelling); text / text_list values are full-text matched (all words present).
        search_in (list[SearchTargetModel] | None): What to search — the fields (content and/or
            metadata) and modalities (semantic/lexical). None searches content on both axes
            (unchanged default). A target naming a vector the collection never indexed → 422.
        return_fields (list[str] | None): The hit fields to return — SearchHitModel field names,
            plus ``metadata.<field>`` to keep a single metadata entry. ``chunk_id`` and
            ``document_id`` are ALWAYS returned (a hit's identity). None returns the full hit
            (unchanged default). An unknown name → 422 listing the allowed names.
        group_by (Literal["document"] | None): ``"document"`` caps how many hits one document may
            contribute (``max_per_document``); None = no grouping (unchanged default).
        max_per_document (int): The per-document cap when ``group_by="document"`` (1-10, default 1);
            only valid together with ``group_by``.
        min_score (float | None): Drop the hits whose final ``score`` is below this threshold (on the
            scale named by the response's ``score_kind``). None = no threshold (unchanged default).
        rerank (bool | None): Override the collection's rerank stage for this request — False skips
            it, True requires it (422 when the search graph has none). None = the graph decides.
        fusion (Literal["rrf", "dbsf"] | None): Override the retrieve node's fusion strategy for this
            request. None = the graph's configured fusion.
        debug (bool): Add each hit's ``fusion_score`` (and ``rerank_score`` when reranked).
    """

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, description="The natural-language query to search for.")
    limit: int = Field(default=10, ge=1, le=100, description="Number of fused results.")
    filters: dict[str, Any] | None = Field(
        default=None,
        description="Metadata filters, ANDed across fields: {field: value}. A scalar = equality "
        "(string/enum/keyword_list match case-insensitively); a list = any-of (max 100); an object = "
        'ONE operator: {"eq": v}, {"in": [..]}, {"not": v}, {"not_in": [..]} (exclusion — string '
        'values exclude every case variant), {"contains": "sub"} / {"prefix": "pre"} '
        "(string/enum/keyword_list: case-insensitive match against stored values, >500 matches → "
        '422; text fields: contains = full-text, no prefix), {"exists": true|false} (value present '
        '/ absent-null-empty), or range bounds {"gte","gt","lte","lt"} on integer/float/datetime '
        "fields (datetime bounds = ISO-8601 strings). Only filterable fields; an operator not valid "
        "for the field type → 422 listing the valid ones. A value no document stores yields a "
        "response hint with the closest stored values. GET /collections/{id}/describe lists the "
        "fields, their types and real values.",
    )
    search_in: list[SearchTargetModel] | None = Field(
        default=None,
        description="Fields × modalities to search (content and/or metadata). None → content on "
        "both semantic and lexical (the unchanged default).",
    )
    return_fields: list[str] | None = Field(
        default=None,
        max_length=64,
        description="The hit fields to return (a lean response): any hit field name (chunk_id, "
        "document_id, filename, document_title, heading_path, metadata, score, text, chunk_index, "
        "token_count, block_ids, page, page_number, bbox, block_locations) or 'metadata.<field>' to "
        "keep one metadata entry: a filterable document field, or a chunk-scope field (its value "
        "for each hit's chunk, read for the page in one query; whole 'metadata' never carries "
        "chunk fields). Any other metadata name → 422. chunk_id and document_id are ALWAYS "
        "returned. Omitted fields are "
        "ABSENT from each hit (not null), and their hydration reads are skipped (e.g. no geometry "
        "read without page/page_number/bbox/block_ids/block_locations). None → the full hit. An "
        "unknown name → 422 listing the allowed names.",
    )
    group_by: Literal["document"] | None = Field(
        default=None,
        description="'document' → no document contributes more than max_per_document hits: the "
        "final ranking (after fusion and any rerank) keeps its order and the page is filled with "
        "the next best hits of other documents. Fewer than `limit` hits come back when the "
        "collection holds too few matching documents. None → no grouping.",
    )
    max_per_document: int = Field(
        default=1,
        ge=1,
        le=10,
        description="Per-document hit cap when group_by='document' (default 1). Only valid "
        "together with group_by.",
    )

    min_score: float | None = Field(
        default=None,
        ge=0.0,
        description="Drop hits whose final score is below this threshold, applied AFTER the final "
        "ranking (and before group_by). The scale is the response's score_kind: "
        "'cross_encoder_rerank' is a [0, 1] relevance score (a meaningful absolute cut, e.g. 0.3); "
        "'rrf_fusion'/'dbsf_fusion' are rank-based / normalised fusion aggregates that can exceed "
        "1.0 and are NOT comparable across queries — a threshold on them is a coarse filter only; "
        "'raw_dense' is a cosine similarity and 'raw_sparse' an unbounded sparse/BM25 score. "
        "Fewer than `limit` hits come back when hits fall below it. None → no threshold.",
    )
    rerank: bool | None = Field(
        default=None,
        description="Override the collection's rerank stage for this request: false skips it (the "
        "fusion-ranked hits are returned; the reranker is never called), true requires it — 422 when "
        "the collection's search pipeline has no rerank stage. None → the pipeline decides.",
    )
    fusion: Literal["rrf", "dbsf"] | None = Field(
        default=None,
        description="Override how the dense and sparse branches are fused for this request: 'rrf' "
        "(Reciprocal Rank Fusion, rank-based) or 'dbsf' (Distribution-Based Score Fusion, lets a "
        "confident axis dominate). None → the collection's configured fusion.",
    )
    debug: bool = Field(
        default=False,
        description="True → each hit also carries fusion_score (its retrieval fusion score) and, "
        "when a rerank stage re-scored it, rerank_score. False → neither key is present.",
    )

    @model_validator(mode="before")
    @classmethod
    def _query_required_or_browse(cls, data: Any) -> Any:
        """Reject a missing/blank query with a pointer to the query-less browse endpoint."""
        # 1. A filters-only call is a browse, not a search — say where to go instead of a bare 422.
        if isinstance(data, dict):
            query = data.get("query")
            if query is None or (isinstance(query, str) and not query.strip()):
                raise ValueError(_BLANK_QUERY_MESSAGE)
        return data

    @model_validator(mode="after")
    def _grouping_knob_needs_group_by(self) -> "SearchRequest":
        """Reject a max_per_document sent without group_by — it would be silently ignored."""
        # 1. The cap only means something under a grouping; an orphan knob is a caller mistake.
        if "max_per_document" in self.model_fields_set and self.group_by is None:
            raise ValueError("max_per_document requires group_by='document'")
        return self

    @field_validator("query")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        """Strip the query; a whitespace-only one never reaches the embedder (spend on nothing)."""
        # The "before" validator already rejected a blank query with the browse pointer; this keeps
        # the stripped text (and stays a backstop for a non-dict input path).
        stripped = value.strip()
        if not stripped:
            raise ValueError(_BLANK_QUERY_MESSAGE)
        return stripped


__all__ = [
    "SearchTargetModel",
    "SearchRequest",
]
