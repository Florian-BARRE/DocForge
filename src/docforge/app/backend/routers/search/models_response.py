# ====== Code Summary ======
# Pydantic response models for the search router — the ranked, hydrated chunk hits out. A hit is
# the flat, client-facing view of a hydrated chunk hit (the Postgres chunk row plus its fused
# Qdrant score); the rich chunk relations stay out of the vector path (lean-vector).

# ====== Standard Library Imports ======
from typing import Any

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field


class BlockLocationModel(BaseModel):
    """
    One source block's location on the page — enough for a UI to draw a box over the hit.

    Attributes:
        page (int | None): The 0-based page index the block sits on (as stored on the IR block). None
            for a page-less document (no page render) — distinct from a genuine page index 0.
        page_number (int | None): The 1-based page number (``page + 1``) — the page as a reader counts
            it; prefer it for citation. None when ``page`` is None.
        bbox (list[float]): The block's bounding box as ``[x0, y0, x1, y1]``, NORMALISED to [0, 1] —
            the frontend multiplies each component by the page image's width/height to get pixels.
    """

    page: int | None = Field(
        description="0-based page index the block sits on (prefer page_number for citation); None "
        "for a page-less document (no page render).",
    )
    page_number: int | None = Field(
        default=None,
        description="1-based page number (page + 1) — the page as a reader counts it; use it to "
        "cite. None for a page-less document.",
    )
    bbox: list[float] = Field(
        description="Bounding box [x0, y0, x1, y1] NORMALISED to [0, 1] — multiply by the page "
        "image width/height to draw it in pixels.",
    )


class SearchHitModel(BaseModel):
    """
    One ranked search result — the flat view of a hydrated chunk hit.

    Attributes:
        chunk_id (str): The chunk's UUID (doubles as its Qdrant point id).
        document_id (str): The document the chunk belongs to.
        score (float): The fused RRF score (higher is better).
        text (str): The chunk's enriched text.
        chunk_index (int): The chunk's ordinal within its document.
        token_count (int): The chunk's token count.
        block_ids (list[str]): The IR block ids the chunk was assembled from (assembly order).
        page (int | None): The 0-based page index of the chunk's primary (leading) block.
        page_number (int | None): The 1-based page number (``page + 1``) — cite this one.
        bbox (list[float] | None): The primary block's NORMALISED [0, 1] bounding box.
        block_locations (list[BlockLocationModel]): Every source block's page + bbox (draw them all).
        fusion_score (float | None): The retrieval fusion score — only with ``debug=true``.
        rerank_score (float | None): The rerank score — only with ``debug=true`` on a reranked hit.

    Every field but the identity (``chunk_id``, ``document_id``) is optional in the wire schema: a
    request's ``return_fields`` projection omits the unrequested keys (absent, not null). Without a
    projection every field is always present.
    """

    chunk_id: str = Field(description="The chunk's UUID.")
    document_id: str = Field(description="The owning document's UUID.")
    filename: str | None = Field(
        default=None, description="The source document's filename — the hit's human identity."
    )
    document_title: str | None = Field(
        default=None,
        description="The source document's DISPLAY title: the value of the collection's "
        "title_field when configured and set on the document, else the parsed title (empty → null).",
    )
    heading_path: list[str] = Field(
        default_factory=list,
        description="The chunk's section ancestry, top-down (e.g. ['Article 7 — Audit rights']) — "
        "so a hit self-cites the section/clause it came from. Empty when the chunk sits under no "
        "section.",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="The document's filterable metadata (field → value) — so a hit self-cites "
        "without a second GET /documents/{id} — plus the chunk-scope fields requested through "
        "return_fields 'metadata.<field>' (this chunk's value).",
    )
    score: float = Field(
        default=0.0,
        description="The hit's ranking score, higher is better. Its meaning is given by the "
        "response-level ``score_kind``: for the default hybrid retrieval it is Qdrant's SERVER-SIDE "
        "FUSION score (Reciprocal Rank Fusion by default, or DBSF) — a RANK-based aggregate, NOT a "
        "cosine similarity or a 0-1 probability; when reranking is enabled it is the cross-encoder "
        "relevance score instead. The absolute magnitude is NOT comparable across queries or "
        "collections — only the relative ordering WITHIN one response is meaningful. On a tiny corpus "
        "(e.g. a single document) the top hit's score can legitimately pin to a round value like "
        "1.0000 — that is expected, not a bug.",
    )
    text: str = Field(default="", description="The chunk's enriched text.")
    chunk_index: int = Field(default=0, description="Ordinal within the document.")
    token_count: int = Field(default=0, description="Token count of the chunk.")
    block_ids: list[str] = Field(
        default_factory=list,
        description="The IR block ids the chunk was assembled from, in assembly order.",
    )
    page: int | None = Field(
        default=None,
        description="0-based page index of the chunk's primary (leading) block — where to draw the "
        "box (prefer page_number for citation). None when the chunk carries no block location.",
    )
    page_number: int | None = Field(
        default=None,
        description="1-based page number (page + 1) of the chunk's primary block — the page as a "
        "reader counts it; use it to cite. None when the chunk carries no block location.",
    )
    bbox: list[float] | None = Field(
        default=None,
        description="The primary block's bounding box [x0, y0, x1, y1], NORMALISED to [0, 1] — "
        "multiply by the page image width/height to draw it. None when unlocated.",
    )
    block_locations: list[BlockLocationModel] = Field(
        default_factory=list,
        description="Every source block's page + NORMALISED bbox — draw one box per block. Empty "
        "when the chunk carries no block location.",
    )
    fusion_score: float | None = Field(
        default=None,
        description="DEBUG only (present when the request set debug=true): the hit's retrieval "
        "fusion score (RRF/DBSF) — equal to score when the hit was not reranked. Absent otherwise.",
    )
    rerank_score: float | None = Field(
        default=None,
        description="DEBUG only (present when the request set debug=true AND a rerank stage "
        "re-scored the hit): the cross-encoder score, equal to score. Absent otherwise.",
    )


class SearchCostModel(BaseModel):
    """
    The priced cost of a single search run's paid text-generation spend.

    Search-time LLM calls (query rewrite / HyDE) are metered like ingestion: their token usage is
    summed over the run and priced against the collection's OWN effective rates (the same numbers the
    estimator and the ingest meter use). A stock search that runs no paid LLM reports zero tokens and
    a 0.0 cost; ``cost_usd`` is null (never a fabricated 0) when a model that DID run has no known rate.

    Attributes:
        prompt_tokens (int): Input tokens billed across the run's paid calls.
        completion_tokens (int): Output tokens billed across the run's paid calls.
        cost_usd (float | None): USD cost, or null when a paid call's model has no known rate.
        call_count (int): How many paid calls (leaves carrying usage) the run made.
    """

    prompt_tokens: int = Field(description="Input tokens billed across the run's paid calls.")
    completion_tokens: int = Field(description="Output tokens billed across the run's paid calls.")
    cost_usd: float | None = Field(
        description="USD cost of the run's paid LLM spend, or null when a model that ran has no "
        "known rate (tokens shown, cost '—')."
    )
    call_count: int = Field(
        description="Number of paid calls (usage-carrying leaves) the run made."
    )


class SearchHint(BaseModel):
    """
    An actionable explanation attached to a (200) search response.

    Emitted when a filter value matches no stored value of its field (even ignoring case) — with the
    closest stored values to retry with — when a filtered search returned no hits (naming the likely
    culprit filter), when ``min_score`` dropped every hit (``field="min_score"``), or when a lexical
    metadata target got no searchable term from the query (only stopwords).

    Attributes:
        field (str): What the hint is about: a filtered or targeted metadata field, or ``min_score``.
        value (Any): The filter value as sent (one list item, or the whole filter value).
        message (str): English, human/agent-readable explanation.
        suggestions (list[str]): Closest stored values to retry with (may be empty).
    """

    field: str = Field(
        description="What the hint is about: a filtered or targeted metadata field, or 'min_score'."
    )
    value: Any = Field(description="The filter value as sent (one list item, or the whole value).")
    message: str = Field(description="English, human/agent-readable explanation of the problem.")
    suggestions: list[str] = Field(
        default_factory=list,
        description="Closest stored values of the field to retry with, best first (may be empty).",
    )


class SearchResponse(BaseModel):
    """
    The result of a hybrid search — the echoed query and its ranked hits.

    Attributes:
        query (str): The query that was searched (echoed for the client).
        hits (list[SearchHitModel]): The hydrated hits, best first.
        score_kind (str): What each hit's ``score`` represents — so the UI can label it correctly.
        cost (SearchCostModel | None): The run's priced paid-LLM spend (rewrite/HyDE), or None when
            the run made no paid call (a stock lexical/dense search with no query-side LLM).
        debug_info (dict | None): Non-fatal diagnostics about how the search ran. None when there
            is nothing to report.
        hints (list[SearchHint]): Actionable hints — unmatched filter values, the culprit of a
            filtered zero-hit search, an over-strict min_score, a stopword-only lexical target.
            Empty otherwise.
    """

    query: str = Field(description="The query that was searched.")
    hits: list[SearchHitModel] = Field(default_factory=list, description="Ranked hits, best first.")
    cost: SearchCostModel | None = Field(
        default=None,
        description="The run's priced search-time LLM spend (query rewrite / HyDE), or null when no "
        "paid call was made.",
    )
    score_kind: str = Field(
        default="rrf_fusion",
        description="What every hit's ``score`` represents, so the UI labels it honestly: "
        "'rrf_fusion' (Reciprocal Rank Fusion of the dense+sparse branches — the default; "
        "rank-based, not a similarity), 'dbsf_fusion' (Distribution-Based Score Fusion), or "
        "'cross_encoder_rerank' (a cross-encoder relevance score, when reranking is enabled), "
        "'raw_dense' (the search queried ONE dense vector — no fusion ran — so the score is its "
        "cosine similarity) or 'raw_sparse' (ONE sparse vector — its raw sparse dot / BM25 score, "
        "unbounded). Fusion scores are only comparable within one response; a round 1.0000 on a "
        "tiny/single-doc corpus is normal.",
    )
    debug_info: dict[str, Any] | None = Field(
        default=None,
        description="Non-fatal diagnostics about how the search ran. None when empty.",
    )
    hints: list[SearchHint] = Field(
        default_factory=list,
        description="Actionable hints: a filter value that matches no stored value (even ignoring "
        "case) with the closest stored values, the likely culprit filter of a filtered search that "
        "returned no hits, a min_score that dropped every hit, or a lexical metadata target the "
        "query gave no searchable term to. Empty when there is nothing to report.",
    )


__all__ = [
    "BlockLocationModel",
    "SearchHitModel",
    "SearchCostModel",
    "SearchHint",
    "SearchResponse",
]
