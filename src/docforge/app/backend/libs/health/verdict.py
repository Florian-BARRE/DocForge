# ====== Code Summary ======
# HealthVerdictResolver — the pure roll-up of a collection's raw health signals (both graphs'
# buildability, the per-side provider sweeps, the vector count) into the headline the UI drives its
# banner from: an honest ``verdict`` plus a human-readable ``reason``, and the independent search
# ``search_operational`` tri-state. It encodes ONE policy in one place and, crucially, keeps four
# distinct realities apart that a binary up/down would conflate:
#   * empty  — providers reachable, graphs build, but nothing indexed yet (NEUTRAL, not a fault).
#   * ingest_unavailable — the ingest pipeline is structurally invalid, so NEW documents cannot be
#     ingested; an existing index is still searchable, so this is NOT a global outage.
#   * degraded — a real runtime fault worth attention: a provider actually used is unreachable, OR
#     one or more documents failed ingestion (both flip the collection into the "needs attention" bucket).
#   * down — search itself cannot be served (broken search graph or unreachable query embedder).
# It also owns the two rules of the recorded probe: the ``reachability`` outcome a probe stores on the
# collection, and the fleet LIST verdict derived from that stored outcome (``unchecked`` without one).

# ====== Standard Library Imports ======
from dataclasses import dataclass

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.reachability import ProbeStatus, ProviderProbeResult

# ====== Local Project Imports ======
from .models import (
    CollectionListVerdict,
    HealthVerdict,
    ProbeOutcome,
    SearchOperational,
    StoredHealthProbe,
)

# The probe outcomes that mean a provider is unusable right now (a real reachability/credential
# failure, OR an endpoint refused by the egress allowlist). ``ok`` is healthy; ``skipped``/
# ``not_configured`` mean there was nothing to reach.
_DOWN_STATUSES = frozenset({ProbeStatus.UNREACHABLE, ProbeStatus.AUTH_FAILED, ProbeStatus.BLOCKED})

# The reranker is the one non-critical provider: search still returns (un-re-ranked) results without
# it, so a down reranker DEGRADES rather than takes the collection DOWN.
_NONCRITICAL_FAMILIES = frozenset({"rerank"})


@dataclass(frozen=True, slots=True)
class HealthRollup:
    """The rolled-up overall verdict plus the human-readable reason the banner shows."""

    verdict: HealthVerdict
    reason: str


class HealthVerdictResolver:
    """Static roll-up of raw health signals into the overall verdict/reason + the search verdict."""

    logger = loggerplusplus.bind(identifier="HealthVerdictResolver")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("HealthVerdictResolver is a static-only class and cannot be instantiated.")

    @staticmethod
    def __is_down(probe: ProviderProbeResult) -> bool:
        """Whether a probe outcome means the provider is unusable now."""
        return probe.status in _DOWN_STATUSES

    @classmethod
    def __first_down(cls, providers: list[ProviderProbeResult]) -> ProviderProbeResult | None:
        """The first unreachable/mis-authenticated provider, or None when all are usable."""
        return next((p for p in providers if cls.__is_down(p)), None)

    @classmethod
    def __query_embedder_down(cls, search_providers: list[ProviderProbeResult]) -> bool:
        """
        Whether the query embedder cannot be reached — the one provider search cannot do without.

        No embedder in the sweep at all (the collection wired none, or its embed blob is malformed
        so the rebuild yielded nothing) is treated as down: a query cannot be encoded either way.
        """
        embedders = [p for p in search_providers if p.family == "embed"]
        return not embedders or any(cls.__is_down(p) for p in embedders)

    @staticmethod
    def __down_reason(search_buildable: bool, search_providers: list[ProviderProbeResult]) -> str:
        """Explain WHY search cannot be served (broken graph vs unreachable/missing embedder)."""
        # 1. A structurally invalid search graph cannot run at all.
        if not search_buildable:
            return (
                "Search is unavailable — the collection's search pipeline is structurally invalid "
                "and must be repaired before any query can be served."
            )
        # 2. Otherwise the query embedder is the culprit: unreachable, or none configured.
        embedders = [p for p in search_providers if p.family == "embed"]
        down = next((p for p in embedders if p.status in _DOWN_STATUSES), None)
        if down is not None:
            return (
                f"Search is unavailable — the query embedder is unreachable "
                f"({down.kind}: {down.detail})."
            )
        return "Search is unavailable — the collection has no query embedder configured."

    @staticmethod
    def __ingest_unavailable_reason(vector_count: int) -> str:
        """Explain that ingestion is blocked while (possibly) leaving existing search intact."""
        base = (
            "New documents cannot be ingested — the ingestion pipeline is structurally invalid "
            "(fix the pipeline configuration to resume ingestion)"
        )
        if vector_count > 0:
            return base + "; search over the already-indexed documents still works."
        return base + "."

    @staticmethod
    def __degraded_reason(down: ProviderProbeResult) -> str:
        """Name the unreachable provider and the side of the pipeline it sits on."""
        side = "ingest" if down.side == "ingest" else "search"
        return (
            f"A required provider is unreachable — {side} node '{down.kind}' "
            f"({down.family}): {down.detail}."
        )

    @staticmethod
    def __failed_docs_reason(failed_count: int) -> str:
        """Name how many documents failed ingestion so the banner is actionable."""
        plural = "s" if failed_count != 1 else ""
        return f"{failed_count} document{plural} failed ingestion — reingest or inspect the jobs."

    @classmethod
    def overall(
        cls,
        *,
        ingest_buildable: bool,
        search_buildable: bool,
        ingest_providers: list[ProviderProbeResult],
        search_providers: list[ProviderProbeResult],
        vector_count: int,
        failed_count: int = 0,
    ) -> HealthRollup:
        """
        Roll the raw signals up into the overall verdict + a human-readable reason.

        The precedence is worst-actionable-first, and deliberately keeps "cannot ingest" apart from
        "cannot search": a collection with a broken ingest blob but a live index + working search is
        ``ingest_unavailable`` (still queryable), NOT ``down``.

        Args:
            ingest_buildable (bool): Whether the ingest graph builds + structurally validates.
            search_buildable (bool): Whether the search graph builds + structurally validates.
            ingest_providers (list[ProviderProbeResult]): The ingest-side reachability sweep.
            search_providers (list[ProviderProbeResult]): The search-side sweep (embedder + reranker).
            vector_count (int): The collection's indexed vector count.
            failed_count (int): The collection's count of FAILED documents (latest per-document
                state). Any failure flips an otherwise-healthy collection to ``degraded`` so it
                surfaces in the "needs attention" bucket — even when the index is empty.

        Returns:
            HealthRollup: The verdict (operational / empty / degraded / ingest_unavailable / down)
            and the reason string the UI surfaces as the banner's first line.
        """
        # 1. Search inoperable = the collection cannot answer queries at all → DOWN (its core job).
        if not search_buildable or cls.__query_embedder_down(search_providers):
            return HealthRollup(
                HealthVerdict.DOWN, cls.__down_reason(search_buildable, search_providers)
            )

        # 2. Search works, but the ingest graph is structurally invalid → new docs cannot be
        #    ingested. An existing index stays searchable, so this is NOT a global outage.
        if not ingest_buildable:
            return HealthRollup(
                HealthVerdict.INGEST_UNAVAILABLE, cls.__ingest_unavailable_reason(vector_count)
            )

        # 3. Both graphs build — a provider actually used being unreachable is a real runtime fault.
        down = cls.__first_down(ingest_providers + search_providers)
        if down is not None:
            return HealthRollup(HealthVerdict.DEGRADED, cls.__degraded_reason(down))

        # 4. Graphs build and every provider is reachable, but documents actually FAILED to ingest →
        #    the collection needs attention (reuse DEGRADED). Ranked above empty/operational because a
        #    failure is a fault even when nothing landed in the index.
        if failed_count > 0:
            return HealthRollup(HealthVerdict.DEGRADED, cls.__failed_docs_reason(failed_count))

        # 5. Everything reachable and buildable, but nothing indexed yet → NEUTRAL empty/pending.
        if vector_count == 0:
            return HealthRollup(
                HealthVerdict.EMPTY,
                "No documents are indexed yet — the collection is ready to ingest.",
            )

        # 6. Index populated, providers reachable, both graphs build.
        return HealthRollup(
            HealthVerdict.OPERATIONAL,
            f"Operational — {vector_count} vectors indexed and all providers reachable.",
        )

    @classmethod
    def search(
        cls,
        *,
        search_buildable: bool,
        providers: list[ProviderProbeResult],
    ) -> SearchOperational:
        """
        Roll the search-side signals up into the tri-state search-operational verdict.

        Independent of the overall verdict: it answers "can a query be served right now" for the UI's
        search box. An EMPTY index is NOT degraded here — search runs fine, it just returns nothing.

        Args:
            search_buildable (bool): Whether the search graph builds + validates.
            providers (list[ProviderProbeResult]): The search sweep (query embedder + reranker).

        Returns:
            SearchOperational: ``False`` when the search graph is unbuildable or the query embedder
            is down; ``"degraded"`` when the embedder is fine but the reranker is down; else ``True``.
        """
        # 1. No graph, or the query embedder cannot be reached — nothing can be served.
        if not search_buildable or cls.__query_embedder_down(providers):
            return False
        # 2. Embedder healthy — a down reranker degrades (results are un-re-ranked) but still serve.
        reranker_down = any(
            p.family in _NONCRITICAL_FAMILIES and cls.__is_down(p) for p in providers
        )
        if reranker_down:
            return "degraded"
        # 3. Embedder healthy, reranker (if any) healthy — search serves.
        return True

    @classmethod
    def reachability(
        cls,
        *,
        search_buildable: bool,
        ingest_providers: list[ProviderProbeResult],
        search_providers: list[ProviderProbeResult],
    ) -> ProbeOutcome:
        """
        Reduce one probe's sweeps to the outcome recorded on the collection for the fleet list.

        Only provider reachability (plus the search graph, without which nothing is served): index
        size and failed documents are fresh DB facts the list reads itself, never frozen here.

        Args:
            search_buildable (bool): Whether the search graph builds + validates.
            ingest_providers (list[ProviderProbeResult]): The ingest-side reachability sweep.
            search_providers (list[ProviderProbeResult]): The search-side sweep.

        Returns:
            ProbeOutcome: down (no query can be served), degraded (a provider down), else reachable.
        """
        # 1. The same "search cannot be served" rule as the overall verdict's DOWN.
        if not search_buildable or cls.__query_embedder_down(search_providers):
            return ProbeOutcome.DOWN
        # 2. Any other provider down (an ingest provider, the reranker) degrades the collection.
        if cls.__first_down(ingest_providers + search_providers) is not None:
            return ProbeOutcome.DEGRADED
        return ProbeOutcome.REACHABLE

    @staticmethod
    def listed(
        *, ingest_buildable: bool, probe: StoredHealthProbe | None, chunk_count: int
    ) -> CollectionListVerdict:
        """
        Derive the fleet list's verdict — no probe runs here, the last RECORDED one is read.

        Args:
            ingest_buildable (bool): Whether the stored ingest blob heals, builds and validates.
            probe (StoredHealthProbe | None): The last probe of the CURRENT blobs (None: never probed,
                or the recorded probe ran on blobs that have changed since).
            chunk_count (int): The collection's Postgres chunk count.

        Returns:
            CollectionListVerdict: The list verdict; never empty/operational without a probe.
        """
        # 1. A structurally invalid ingest pipeline is certain without any probe — surface it first.
        if not ingest_buildable:
            return CollectionListVerdict.CANNOT_INGEST
        # 2. No probe of these blobs: say so, never "ready".
        if probe is None:
            return CollectionListVerdict.UNCHECKED
        # 3. The recorded reachability outcome, worst first.
        if probe.outcome is ProbeOutcome.DOWN:
            return CollectionListVerdict.DOWN
        if probe.outcome is ProbeOutcome.DEGRADED:
            return CollectionListVerdict.DEGRADED
        # 4. Providers reachable: the fresh chunk count splits empty (NEUTRAL) from operational.
        if chunk_count == 0:
            return CollectionListVerdict.EMPTY
        return CollectionListVerdict.OPERATIONAL


__all__ = ["HealthVerdictResolver", "HealthRollup"]
