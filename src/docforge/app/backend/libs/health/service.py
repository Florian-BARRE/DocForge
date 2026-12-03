# ====== Code Summary ======
# CollectionHealthService — the on-demand, ZERO-SPEND operational health of one collection. It builds
# the collection's two graphs (ingest, search) exactly as a real run would (healing + build +
# validate, failures captured not raised), sweeps every provider-hosted leaf for reachability via the
# shared reachability seam (ingest sweep + search sweep — query embedder + reranker), reads the raw
# vector-index size + last successful ingest, and rolls it all up into the operational verdict. It
# enqueues NO job and never runs the engine — the sweep only calls node.preflight(). Its one write is
# the probe RECORD on the collection row (outcome category, date, blob fingerprint), which the fleet
# list reads: ``summarize_structural`` is that list's counterpart, CHEAP and probe-free (the structural
# verdict + batched DB counters + the recorded probe of the current blobs, NO sweep, NO Qdrant
# round-trip), so rendering the list never probes every provider of every collection.

# ====== Standard Library Imports ======
import uuid
from datetime import UTC, datetime
from functools import lru_cache

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.ingest import IngestPipeline
from shared_libs.pipelines.reachability import (
    ProviderEgressPolicy,
    ProviderProbeResult,
    ReachabilitySweep,
    SearchReachabilitySweep,
)
from shared_libs.pipelines.validation import GraphValidator
from shared_libs.services.db import Database
from shared_libs.services.db.postgresql.tables import Collection

# ====== Local Project Imports ======
from ..blob_hash import BlobHasher
from .buildability_cache import BuildabilityCache
from .graph_builds import CollectionGraphBuilder, GraphBuildOutcome
from .models import (
    CollectionHealthResponse,
    CollectionHealthSummary,
    CollectionListVerdict,
    IngestHealth,
    ProbeOutcome,
    RecordedProbe,
    SearchHealth,
    SearchIndex,
)
from .probe_record import HealthProbeRecord
from .verdict import HealthVerdictResolver

# The buildability cache key for the stock default ingest blob — a constant sentinel so collections
# with no configured pipeline never need the default blob reconstructed or hashed per list render.
_STOCK_DEFAULT_KEY = "__stock_default_ingest__"


@lru_cache(maxsize=1)
def _default_ingest_blob() -> dict:
    """
    The serialised stock ingest blob, built ONCE per process and reused (read-only).

    Returns:
        dict: The stock ingest topology in plain-dict form.
    """
    return IngestPipeline.default_blob().model_dump(mode="json")


class CollectionHealthService(LoggerClass):
    """Composes a collection's operational-health snapshot from build + reachability + index reads."""

    def __init__(
        self,
        database: Database,
        builder: PipelineBuilder,
        validator: GraphValidator,
        egress_policy: ProviderEgressPolicy | None = None,
    ) -> None:
        """
        Args:
            database (Database): The shared data facade (collections, jobs, vector count).
            builder (PipelineBuilder): The shared graph builder (reused, stateless).
            validator (GraphValidator): The shared structural validator (reused, stateless).
            egress_policy (ProviderEgressPolicy | None): The provider egress allowlist gate. When
                set (a non-empty allowlist) a provider whose base_url host is not allowed is reported
                ``blocked`` and NEVER probed — so this READ endpoint cannot be used as a network
                scanner of the internal Docker network. None / empty allowlist → probe as before.
        """
        LoggerClass.__init__(self)
        self._database = database
        self._builder = builder
        self._validator = validator
        self._ingest_sweep = ReachabilitySweep()
        self._search_sweep = SearchReachabilitySweep()
        self._egress_policy = egress_policy
        # Memoizes ingest-blob buildability for the fleet list, keyed by the blob's content hash —
        # so rendering the list is a dict lookup per collection, not a heal+build+validate each time.
        self._buildability_cache = BuildabilityCache()

    async def __sweep_ingest(self, ingest: GraphBuildOutcome) -> list[ProviderProbeResult]:
        """Sweep the ingest graph's provider leaves (empty when the graph did not build)."""
        if ingest.group is None:
            return []
        return await self._ingest_sweep.sweep(
            ingest.group, side="ingest", policy=self._egress_policy
        )

    async def __sweep_search(
        self, pipeline_blob: dict, search: GraphBuildOutcome
    ) -> list[ProviderProbeResult]:
        """
        Sweep the search graph's providers (query embedder + reranker) when it built.

        The query embedder is rebuilt from the INGEST blob (the shared vector space); a malformed
        embed config there would make the rebuild raise — captured here so a bad blob degrades the
        report rather than 500-ing the endpoint.
        """
        if search.group is None:
            return []
        try:
            return await self._search_sweep.sweep(
                pipeline_blob, search.group, policy=self._egress_policy
            )
        except Exception as exc:  # noqa: BLE001 — a bad embed blob must not crash the probe.
            self.logger.warning(f"Search reachability sweep failed: {type(exc).__name__}: {exc}")
            return []

    async def check(self, collection_id: uuid.UUID) -> CollectionHealthResponse | None:
        """
        Build the full operational-health snapshot for a collection (None when unknown).

        Args:
            collection_id (uuid.UUID): The collection to probe.

        Returns:
            CollectionHealthResponse | None: The snapshot, or None when the collection does not exist.
        """
        # 1. The collection is the source of both blobs — unknown id yields None (router → 404).
        collection = await self._database.collections.get(collection_id)
        if collection is None:
            return None

        # 2. Build both graphs the SAME way a real run does, capturing (not raising) any build error.
        stored_pipeline = collection.pipeline or IngestPipeline.default_blob().model_dump(
            mode="json"
        )
        ingest_build = CollectionGraphBuilder.build_ingest(
            self._builder, self._validator, stored_pipeline
        )
        search_build = CollectionGraphBuilder.build_search(
            self._builder, self._validator, collection.search
        )

        # 3. Reachability — probe every provider leaf of both graphs (outside the nodes; no spend).
        ingest_providers = await self.__sweep_ingest(ingest_build)
        search_providers = await self.__sweep_search(stored_pipeline, search_build)

        # 4. Index facts — raw vector count, last successful ingest, and any failed documents. The
        #    failed count is the LATEST per-document state (flips back to DONE on reingest), so it
        #    never over-reports the way lingering per-run job rows would.
        vector_count = await self._database.collections.vector_count(collection_id)
        last_ingest_at = await self._database.jobs.last_successful_ingest_at(collection_id)
        failed_docs = await self._database.documents.count_failed(collection_id)

        # 5. Roll the raw signals up into the headline verdict + reason and the search tri-state.
        rollup = HealthVerdictResolver.overall(
            ingest_buildable=ingest_build.buildable,
            search_buildable=search_build.buildable,
            ingest_providers=ingest_providers,
            search_providers=search_providers,
            vector_count=vector_count,
            failed_count=failed_docs,
        )
        search_operational = HealthVerdictResolver.search(
            search_buildable=search_build.buildable,
            providers=search_providers,
        )

        # 6. Record the reachability outcome on the row, for the fleet list (never fails the probe).
        checked_at = datetime.now(UTC)
        await self.__record(
            collection,
            HealthVerdictResolver.reachability(
                search_buildable=search_build.buildable,
                ingest_providers=ingest_providers,
                search_providers=search_providers,
            ),
            checked_at,
        )

        # 7. Assemble the response contract.
        return CollectionHealthResponse(
            collection_id=str(collection_id),
            verdict=rollup.verdict,
            reason=rollup.reason,
            checked_at=checked_at,
            ingest=IngestHealth(
                buildable=ingest_build.buildable,
                build_error=ingest_build.error,
                providers=ingest_providers,
            ),
            search=SearchHealth(
                buildable=search_build.buildable,
                search_operational=search_operational,
                build_error=search_build.error,
                providers=search_providers,
                index=SearchIndex(vector_count=vector_count, last_ingest_at=last_ingest_at),
            ),
        )

    async def __record(
        self, collection: Collection, outcome: ProbeOutcome, checked_at: datetime
    ) -> None:
        """
        Store this probe's outcome on the collection row — best effort, never failing the probe.

        The write is conditional on the row still holding the probed blobs, so a probe that raced a
        newer blob write is dropped instead of overwriting that write's own probe.

        Args:
            collection (Collection): The probed row (its blobs are the write's condition).
            outcome (ProbeOutcome): The reachability outcome to store.
            checked_at (datetime): When the probe ran.
        """
        try:
            recorded = await self._database.collections.record_health_probe(
                collection.id,
                HealthProbeRecord.build(collection, outcome, checked_at),
                pipeline=collection.pipeline,
                search=collection.search,
            )
        except Exception as exc:  # noqa: BLE001 — recording is best effort; the probe result stands.
            self.logger.warning(
                f"Health probe not recorded (collection_id={collection.id}): {type(exc).__name__}"
            )
            return
        if not recorded:
            self.logger.info(
                f"Health probe not recorded (collection_id={collection.id}): blobs changed meanwhile"
            )

    def summarize_structural(
        self,
        collections: list[Collection],
        *,
        doc_counts: dict[uuid.UUID, int],
        chunk_counts: dict[uuid.UUID, int],
        last_ingests: dict[uuid.UUID, datetime],
    ) -> dict[uuid.UUID, CollectionHealthSummary]:
        """
        Roll up a CHEAP health summary for every fleet collection — the list's single server-side
        source of truth for the dashboard cards.

        PURE (no I/O): the structural verdict from each stored blob's buildability (in-memory heal +
        build + validate, cached) and the caller-supplied BATCHED counters, plus the probe RECORDED on
        the row for its current blobs (``probe`` null when there is none: unchecked). It never probes a
        provider nor hits Qdrant (the detail endpoint and the probe after each blob write own the live
        sweep), so rendering the list costs three grouped DB queries (fetched by the caller) + a few
        in-memory graph builds. Ready means ``probe.outcome == reachable``, never the verdict alone.

        Args:
            collections (list[Collection]): The already-loaded fleet rows.
            doc_counts (dict[uuid.UUID, int]): Batched document count per collection (0 when absent).
            chunk_counts (dict[uuid.UUID, int]): Batched chunk count per collection (0 when absent).
            last_ingests (dict[uuid.UUID, datetime]): Batched last-successful-ingest per collection.

        Returns:
            dict[uuid.UUID, CollectionHealthSummary]: collection id → its compact health summary.
        """
        # 1. Per collection: the structural verdict (buildability cached by blob hash + the chunk
        #    count), the recorded probe of the current blobs, and the caller's batched counts —
        #    never a provider sweep or a Qdrant call.
        summaries: dict[uuid.UUID, CollectionHealthSummary] = {}
        for collection in collections:
            probe = HealthProbeRecord.current(collection)
            chunk_count = chunk_counts.get(collection.id, 0)
            summaries[collection.id] = CollectionHealthSummary(
                verdict=self.__list_verdict(
                    ingest_buildable=self.__buildable(collection), chunk_count=chunk_count
                ),
                probe=(
                    RecordedProbe(outcome=probe.outcome, checked_at=probe.checked_at)
                    if probe is not None
                    else None
                ),
                doc_count=doc_counts.get(collection.id, 0),
                chunk_count=chunk_count,
                last_ingest_at=last_ingests.get(collection.id),
            )
        return summaries

    @staticmethod
    def __list_verdict(*, ingest_buildable: bool, chunk_count: int) -> CollectionListVerdict:
        """
        The list's STRUCTURAL verdict — buildability + chunk count, no probe (its values are frozen
        for released SDKs; reachability is the separate ``probe`` field).

        Args:
            ingest_buildable (bool): Whether the stored ingest blob heals, builds and validates.
            chunk_count (int): The collection's Postgres chunk count.

        Returns:
            CollectionListVerdict: empty / operational / cannot_ingest.
        """
        # 1. A structurally invalid ingest pipeline blocks new ingestion — surface it first.
        if not ingest_buildable:
            return CollectionListVerdict.CANNOT_INGEST
        # 2. Buildable: nothing chunked yet → empty (NOT "ready": the probe field says that).
        if chunk_count == 0:
            return CollectionListVerdict.EMPTY
        return CollectionListVerdict.OPERATIONAL

    def __buildable(self, collection: Collection) -> bool:
        """
        Whether a collection's ingest blob builds — memoized by the blob's content hash.

        A configured pipeline keys by its content hash; a collection with none keys by the stock
        sentinel (so the default blob is reconstructed + hashed at most once per process). On a miss
        the verdict is computed via the EXACT worker heal+build+validate path, then cached.

        Args:
            collection (Collection): The fleet row whose stored pipeline blob is assessed.

        Returns:
            bool: Whether the collection's ingest blob heals, builds and validates.
        """
        # 1. Pick the cache key without materialising the default blob when the pipeline is empty.
        if collection.pipeline:
            stored_pipeline = collection.pipeline
            key = BlobHasher.digest(stored_pipeline)
        else:
            stored_pipeline = None  # the stock default — only built on an actual cache miss
            key = _STOCK_DEFAULT_KEY

        # 2. Cache hit → a dict lookup; miss → build once (default blob materialised only here).
        return self._buildability_cache.get_or_compute(
            key,
            lambda: (
                CollectionGraphBuilder.build_ingest(
                    self._builder,
                    self._validator,
                    stored_pipeline if stored_pipeline is not None else _default_ingest_blob(),
                ).buildable
            ),
        )


__all__ = ["CollectionHealthService"]
