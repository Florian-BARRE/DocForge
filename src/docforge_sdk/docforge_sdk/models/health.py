# ====== Code Summary ======
# Response models for the health resources, mirrored field-for-field from the DocForge backend router
# models: the bare-root liveness payload (HealthStatus) AND the on-demand collection-health probe
# (GET /collections/{id}/health) — the per-provider reachability sweep, index facts and the rolled-up
# 5-state verdict, plus the summary the collection LIST attaches to every item: the structural verdict,
# the last RECORDED probe of the current blobs (outcome + date) and batched DB counters. The served
# enums are tolerant (an unknown value parses as UNKNOWN), so a newer server never breaks a response.

# ====== Standard Library Imports ======
from datetime import datetime
from typing import Literal

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field

# ====== Local Project Imports ======
from ._tolerant_enum import TolerantStrEnum

# The tri-state search-operational signal: a plain bool for the clear cases plus the "degraded"
# middle (query embedder reachable but the index is empty, or a configured reranker is unreachable).
SearchOperational = bool | Literal["degraded"]


class HealthStatus(BaseModel):
    """
    The public health probe payload.

    Attributes:
        status (str): Liveness marker — always ``"ok"`` when the app is serving.
    """

    status: str = Field(description="Liveness marker — always 'ok' when the app is serving.")


class ProbeStatus(TolerantStrEnum):
    """
    The outcome of probing one provider-hosted node for reachability.

    Tolerant: a value a newer server adds parses as ``UNKNOWN`` instead of failing the health probe.

    Members:
        OK: The endpoint answered (any non-auth status) — reachable with accepted credentials.
        UNREACHABLE: The endpoint never answered (DNS/refused/timeout) or the probe timed out.
        AUTH_FAILED: The endpoint answered but rejected the credentials (HTTP 401/403).
        BLOCKED: The endpoint's host is not on the server's egress allowlist — refused without
            probing.
        NOT_CONFIGURED: A provider that was expected in the graph is absent (nothing to probe).
        SKIPPED: A local action leaf with no endpoint to probe (no preflight override).
        UNKNOWN: A value this SDK does not know (sent by a newer server); never sent by the server.
    """

    OK = "ok"
    UNREACHABLE = "unreachable"
    AUTH_FAILED = "auth_failed"
    BLOCKED = "blocked"
    NOT_CONFIGURED = "not_configured"
    SKIPPED = "skipped"
    UNKNOWN = "unknown"


class ProviderProbeResult(BaseModel):
    """
    One provider-hosted node's reachability outcome within a sweep.

    Attributes:
        node_id (str): The graph-unique id of the probed node.
        kind (str): The node's KIND within its family (e.g. bge_server, mistral).
        family (str | None): The registry family the node belongs to (e.g. embed, ocr, rerank).
        side (str): Which pipeline the node was swept in — 'ingest' or 'search'.
        status (ProbeStatus): The probe outcome.
        endpoint (str | None): The provider's probed base URL (secret-free — never the api_key);
            None when the leaf has no endpoint (skipped) or none is configured.
        detail (str | None): Human-readable reason for a non-ok status (None when ok).
        latency_ms (int | None): Probe round-trip in milliseconds (None when nothing was probed).
    """

    node_id: str = Field(description="The graph-unique id of the probed node.")
    kind: str = Field(description="The node's KIND within its family (e.g. bge_server, mistral).")
    family: str | None = Field(
        default=None,
        description="The registry family the node belongs to (e.g. embed, ocr, rerank).",
    )
    side: str = Field(description="Which pipeline the node was swept in: 'ingest' or 'search'.")
    status: ProbeStatus = Field(description="The probe outcome.")
    endpoint: str | None = Field(
        default=None,
        description="The provider's probed base URL (secret-free — never the api_key); None when "
        "the leaf has no endpoint (skipped) or none is configured.",
    )
    detail: str | None = Field(
        default=None, description="Human-readable reason for a non-ok status (None when ok)."
    )
    latency_ms: int | None = Field(
        default=None, description="Probe round-trip in milliseconds (None when nothing was probed)."
    )


class HealthVerdict(TolerantStrEnum):
    """
    The rolled-up operational verdict of a collection — five honest states, not a binary up/down.

    Tolerant: a value a newer server adds parses as ``UNKNOWN`` instead of failing the health probe.

    Members:
        OPERATIONAL: Index populated, both graphs build, every used provider reachable.
        EMPTY: Providers reachable and graphs build, but nothing indexed yet — NEUTRAL (not a fault).
        DEGRADED: A provider actually used is unreachable/misconfigured — a real runtime fault.
        INGEST_UNAVAILABLE: The ingest pipeline is structurally invalid — new documents cannot be
            ingested; an existing index stays searchable, so this is NOT a global outage.
        DOWN: Search itself cannot be served (broken search graph or unreachable query embedder).
        UNKNOWN: A value this SDK does not know (sent by a newer server); never sent by the server.
    """

    OPERATIONAL = "operational"
    EMPTY = "empty"
    DEGRADED = "degraded"
    INGEST_UNAVAILABLE = "ingest_unavailable"
    DOWN = "down"
    UNKNOWN = "unknown"


class IngestHealth(BaseModel):
    """
    The ingest graph's health: whether it builds and its provider reachability sweep.

    Attributes:
        buildable (bool): Whether the stored ingest blob heals, builds and structurally validates.
        build_error (str | None): The build/validation error when ``buildable`` is false.
        providers (list[ProviderProbeResult]): One reachability outcome per provider-hosted ingest
            action leaf.
    """

    buildable: bool = Field(
        description="Whether the stored ingest blob heals, builds and structurally validates."
    )
    build_error: str | None = Field(
        default=None,
        description="The build/validation error when ``buildable`` is false (None otherwise).",
    )
    providers: list[ProviderProbeResult] = Field(
        default_factory=list,
        description="One reachability outcome per provider-hosted ingest action leaf.",
    )


class SearchIndex(BaseModel):
    """
    The retrieval index facts: how many vectors are stored and when they were last written.

    Attributes:
        vector_count (int): Number of vector points indexed (0 when never ingested).
        last_ingest_at (datetime | None): Finish time of the most recent successful ingest.
    """

    vector_count: int = Field(
        description="Number of vector points indexed for the collection (0 when never ingested)."
    )
    last_ingest_at: datetime | None = Field(
        default=None,
        description="Finish time of the most recent successful ingest (None when there is none).",
    )


class SearchHealth(BaseModel):
    """
    The search graph's health: buildability, provider sweep, index facts and the roll-up.

    Attributes:
        buildable (bool): Whether the collection's search blob (or the stock default) builds.
        search_operational (SearchOperational): true / false / 'degraded' — whether a query can
            actually be served now.
        build_error (str | None): The search-graph build/validation error when not buildable.
        providers (list[ProviderProbeResult]): The query embedder outcome plus the reranker's.
        index (SearchIndex): The collection's vector-index size + last ingest time.
    """

    buildable: bool = Field(
        description="Whether the collection's search blob (or the stock default) builds + validates."
    )
    search_operational: SearchOperational = Field(
        description="true / false / 'degraded' — whether a query can actually be served now."
    )
    build_error: str | None = Field(
        default=None,
        description="The search-graph build/validation error when ``buildable`` is false.",
    )
    providers: list[ProviderProbeResult] = Field(
        default_factory=list,
        description="The query embedder outcome plus the reranker's (when one is configured).",
    )
    index: SearchIndex = Field(description="The collection's vector-index size + last ingest time.")


class CollectionHealthResponse(BaseModel):
    """
    The full on-demand operational health of one collection.

    Attributes:
        collection_id (str): The probed collection's id.
        verdict (HealthVerdict): The rolled-up verdict.
        reason (str): A human-readable, jargon-free first line explaining the verdict.
        checked_at (datetime): When this probe ran (server time, UTC).
        ingest (IngestHealth): The ingest graph's buildability + provider sweep.
        search (SearchHealth): The search graph's buildability + provider sweep.
    """

    collection_id: str = Field(description="The probed collection's id.")
    verdict: HealthVerdict = Field(
        description="The rolled-up verdict: operational/empty/degraded/ingest_unavailable/down."
    )
    reason: str = Field(
        description="A human-readable, jargon-free first line explaining the verdict (the banner "
        "text). Any raw engine detail stays in ingest.build_error / search.build_error.",
    )
    checked_at: datetime = Field(description="When this probe ran (server time, UTC).")
    ingest: IngestHealth = Field(description="The ingest graph's buildability + provider sweep.")
    search: SearchHealth = Field(description="The search graph's buildability + provider sweep.")


class ProbeOutcome(TolerantStrEnum):
    """
    Provider reachability at a collection's last recorded probe (the list's ``health.probe``).

    Tolerant: a value a newer server adds parses as ``UNKNOWN`` instead of failing the list.

    Members:
        REACHABLE: Every provider the collection uses answered.
        DEGRADED: A provider was unreachable, but a query could still be served.
        DOWN: Search could not be served (broken search graph or unreachable query embedder).
        UNKNOWN: A value this SDK does not know (sent by a newer server); never sent by the server.
    """

    REACHABLE = "reachable"
    DEGRADED = "degraded"
    DOWN = "down"
    UNKNOWN = "unknown"


class RecordedProbe(BaseModel):
    """
    The last probe recorded for a collection's CURRENT blobs, as the list serves it.

    Attributes:
        outcome (ProbeOutcome): Provider reachability at that probe.
        checked_at (datetime): When the probe ran (server time, UTC).
    """

    outcome: ProbeOutcome = Field(
        description="reachable / degraded / down — provider reachability at that probe."
    )
    checked_at: datetime = Field(description="When the probe ran (server time, UTC).")


class CollectionListVerdict(TolerantStrEnum):
    """
    The STRUCTURAL verdict the fleet LIST carries — derived from the stored pipeline's buildability +
    cheap DB counters, WITHOUT any provider probe. Provider reachability is the summary's ``probe``.

    Tolerant: a value a newer server adds parses as ``UNKNOWN`` instead of failing the list.

    Members:
        EMPTY: The ingest pipeline builds, but nothing is chunked yet. Not a readiness claim: read
            ``probe`` (``None`` = never probed).
        OPERATIONAL: The ingest pipeline builds and the collection has indexed content.
        CANNOT_INGEST: The stored ingest pipeline is structurally invalid — new documents cannot be
            ingested (the structural counterpart of the detail's ``ingest_unavailable``).
        UNKNOWN: A value this SDK does not know (sent by a newer server); never sent by the server.
    """

    EMPTY = "empty"
    OPERATIONAL = "operational"
    CANNOT_INGEST = "cannot_ingest"
    UNKNOWN = "unknown"


class CollectionHealthSummary(BaseModel):
    """
    The compact per-collection health the fleet LIST carries — the structural verdict, the last
    recorded probe of the current blobs and fresh DB counters, computed server-side ONCE per list
    load (no provider probe on the list request). A collection is ready only when
    ``probe.outcome`` is ``REACHABLE``.

    Attributes:
        verdict (CollectionListVerdict): The structural verdict.
        probe (RecordedProbe | None): The last probe of the current blobs; None = never probed.
        doc_count (int): Number of documents in the collection (0 when none ingested yet).
        chunk_count (int): Number of chunks indexed for the collection, read from Postgres.
        last_ingest_at (datetime | None): Finish time of the most recent successful ingest.
    """

    verdict: CollectionListVerdict = Field(
        description="The structural verdict: empty / operational / cannot_ingest (never the "
        "network-dependent reachability — that is the probe field)."
    )
    probe: RecordedProbe | None = Field(
        default=None,
        description="The last probe of the collection's current blobs (outcome + date); null when "
        "they were never probed, i.e. unchecked.",
    )
    doc_count: int = Field(
        description="Number of documents in the collection (0 when none ingested yet)."
    )
    chunk_count: int = Field(
        description="Number of chunks indexed for the collection, read from Postgres (0 when none)."
    )
    last_ingest_at: datetime | None = Field(
        default=None,
        description="Finish time of the most recent successful ingest (None when there is none).",
    )


__all__ = [
    "HealthStatus",
    "ProbeStatus",
    "ProviderProbeResult",
    "HealthVerdict",
    "IngestHealth",
    "SearchIndex",
    "SearchHealth",
    "CollectionHealthResponse",
    "ProbeOutcome",
    "RecordedProbe",
    "CollectionListVerdict",
    "CollectionHealthSummary",
]
