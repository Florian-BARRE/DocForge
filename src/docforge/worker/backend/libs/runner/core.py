# ====== Code Summary ======
# PipelineRunner — the worker's execution heart: turn a collection's pipeline blob + one source
# document into the run's delivery. It builds and validates the graph (fail-fast, before any
# spend), hands the engine a FRESH run input per job (never reuse: enrich_apply returns the very
# ir object the run input carried), and enforces the OUTPUT CONTRACT: an ingestion pipeline must
# deliver a RunBundle. Persistence lives elsewhere (the translator) — the runner only runs.

# ====== Standard Library Imports ======
import hashlib
import json
import time
from collections.abc import Callable

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass
from pydantic import BaseModel

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import (
    Group,
    NodeExecutionRecord,
)
from shared_libs.pipelines.build import GroupNodeBlob, PipelineBuilder
from shared_libs.pipelines.engine import (
    CacheHook,
    FlowEngine,
    ProgressCallback,
    ResumePoint,
    TraceLevel,
)
from shared_libs.pipelines.reachability import (
    ProbeStatus,
    ProviderEgressPolicy,
    ReachabilitySweep,
)
from shared_libs.pipelines.validation import GraphValidator
from shared_libs.public_models import CollectionContract, RunBundle, SourceDocument

# ====== Local Project Imports ======
from .breadcrumb import FailureBreadcrumb
from .preflight_cache import PreflightCache

# The side stamped on the worker's ingest preflight results (it only sweeps the ingest graph).
_INGEST_SIDE = "ingest"

# Probe outcomes that do NOT fail the run: the endpoint answered (ok) or there was nothing to
# reach (a local leaf with no endpoint). Anything else aborts before the first spend.
_PASSING_STATUSES = frozenset({ProbeStatus.OK, ProbeStatus.SKIPPED})


class PipelineRunError(Exception):
    """Raised when a run cannot start (invalid graph) or did not deliver (failed / no bundle).

    Carries the structured ``breadcrumb`` when the failure came from a specific node, so the worker
    persists WHERE it died (node / kind / item / error type) alongside the free-text message.
    """

    def __init__(
        self,
        message: str,
        breadcrumb: FailureBreadcrumb | None = None,
        record: NodeExecutionRecord | None = None,
    ) -> None:
        """
        Args:
            message (str): The human-readable failure reason.
            breadcrumb (FailureBreadcrumb | None): The structured failing-node breadcrumb, when the
                failure was located to a node (None for pre-run errors like an invalid graph).
            record (NodeExecutionRecord | None): The PARTIAL execution tree the engine already built
                up to (and including) the failing node — carried out on the exception so the worker
                can persist the SAME nested trace a successful run gets (the failed node's record
                carries its ``status=error`` + error). None for a pre-run failure (invalid graph /
                preflight) where no node ran and there is no tree to persist.
        """
        super().__init__(message)
        self.breadcrumb = breadcrumb
        self.record = record


class PipelineRunner(LoggerClass):
    """
    Executes one ingestion run: blob in, RunBundle + execution record out.

    Stateless across runs — safe to share across concurrent jobs (the engine keeps all
    run-scoped state in its RunContext).
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """
        Args:
            clock (Callable[[], float]): The monotonic clock the run's one deadline is read on
                (injected so a test can stand in for the time build and preflight take).
        """
        LoggerClass.__init__(self)
        self._clock = clock
        self._builder = PipelineBuilder()
        self._validator = GraphValidator()
        self._sweep = ReachabilitySweep()

    @staticmethod
    def __blob_hash(blob: GroupNodeBlob | dict) -> str:
        """Stable sha256 of the pipeline blob — the cache key's config axis (a change re-probes).

        Normalises a pydantic ``GroupNodeBlob`` to its JSON-mode dict first so the hash is taken over
        the same canonical shape whether the caller passed a model or a raw dict.
        """
        payload = blob.model_dump(mode="json") if isinstance(blob, BaseModel) else blob
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()

    async def __preflight(
        self,
        group: Group,
        egress_policy: ProviderEgressPolicy | None,
        collection_id: str,
        blob_hash: str,
        cache_ttl_seconds: float,
        startup_wait_budget_seconds: float,
        scope: frozenset[str] | None = None,
    ) -> None:
        """
        Sweep every provider leaf's reachability BEFORE the first spend — fail fast if any is down.

        Delegates the walk + probing to the shared ReachabilitySweep (the same public seam the app's
        on-demand collection-health endpoint uses), then applies the worker's own policy: any leaf
        whose endpoint is unreachable, whose credentials are rejected, or whose host is refused by the
        egress allowlist (``blocked``, never probed) aborts the run before a single byte is read or
        stored. Local leaves (no endpoint) come back ``skipped`` and pass.

        A POSITIVE sweep is memoized per (collection_id, blob_hash) for ``cache_ttl_seconds`` so a
        burst of documents on one warm collection does not re-probe every endpoint per document: a
        fresh hit SKIPS the sweep entirely. Only a clean sweep is remembered — a failure raises before
        the cache write below, so a down endpoint is never cached and is re-probed on the next
        document (a recovered endpoint is never stuck failing); the blob_hash re-probes on any config
        change. ``cache_ttl_seconds <= 0`` disables the cache (always probe).

        Args:
            group (Group): The built + validated pipeline graph.
            egress_policy (ProviderEgressPolicy | None): The egress allowlist gate; a disallowed
                base_url is refused here (``blocked``) before the network probe. None → probe all.
            collection_id (str): The owning collection id — the cache key's isolation axis.
            blob_hash (str): The stable hash of the pipeline blob — the cache key's config axis.
            cache_ttl_seconds (float): TTL for a remembered positive result (<= 0 disables the cache).
            startup_wait_budget_seconds (float): How long a model server still loading may be waited
                for: what is left of the job's timeout (each node also within its own bound).
            scope (frozenset[str] | None): A replay's downstream root ids — only their leaves are
                probed (an upstream converter/parser that will not run is never a reason to abort).
                None sweeps the whole graph.

        Raises:
            PipelineRunError: One or more provider leaves failed preflight (named with their reason).
        """
        # 1. Fresh positive result for this (collection, blob) within the TTL → skip the probe.
        caching = cache_ttl_seconds > 0
        if caching and PreflightCache.is_fresh(collection_id, blob_hash):
            self.logger.debug(
                f"Preflight cache hit for collection {collection_id} — skipping the reachability probe"
            )
            return

        # 2. Structured per-leaf outcomes from the shared sweep (probes run concurrently, capped). A
        #    job WAITS for a model server that is still loading (bounded per node by its
        #    cold_start_wait_seconds and by the job's remaining time) instead of failing; a refused
        #    or unhealthy one still fails fast.
        swept = group
        if scope is not None:
            swept = Group(f"{group.id}.replay", [c for c in group.children if c.id in scope])
        results = await self._sweep.sweep(
            swept,
            _INGEST_SIDE,
            egress_policy,
            startup_wait_budget_seconds=startup_wait_budget_seconds,
        )

        # 3. The worker's policy: anything that is not ok/skipped aborts BEFORE spend, named.
        failures = [
            f"{result.node_id} ({result.kind}): {result.detail}"
            for result in results
            if result.status not in _PASSING_STATUSES
        ]
        if failures:
            raise PipelineRunError(
                f"preflight failed for {len(failures)} node(s) before any spend: "
                + "; ".join(failures)
            )

        # 4. Clean sweep — remember it so the next document on this warm collection skips the probe.
        #    Unreachable (step 3) raised above, so ONLY a success is ever cached.
        if caching:
            PreflightCache.remember(collection_id, blob_hash, cache_ttl_seconds)

    def __remaining(self, timeout_seconds: float, started: float) -> float:
        """What is left of the run's timeout for the engine, after build and preflight.

        Raises:
            PipelineRunError: Nothing is left — the job's timeout ran out before the first stage.
        """
        used = self._clock() - started
        remaining = timeout_seconds - used
        if remaining <= 0:
            raise PipelineRunError(
                f"job timeout reached before the pipeline started: build and preflight used "
                f"{used:.0f} s of the {timeout_seconds:g} s job timeout"
            )
        return remaining

    async def run(
        self,
        blob: GroupNodeBlob | dict,
        source: SourceDocument,
        contract: CollectionContract,
        timeout_seconds: float,
        progress_callback: ProgressCallback | None = None,
        preflight_enabled: bool = True,
        preflight_cache_ttl_seconds: float = 0.0,
        cache_hook: CacheHook | None = None,
        egress_policy: ProviderEgressPolicy | None = None,
        trace_level: TraceLevel = TraceLevel.SHAPE,
        resume: ResumePoint | None = None,
    ) -> tuple[RunBundle, NodeExecutionRecord]:
        """
        Execute one ingestion run end to end.

        Args:
            blob (GroupNodeBlob | dict): The collection's pipeline blob.
            source (SourceDocument): The uploaded document (bytes + declared metadata).
            contract (CollectionContract): The collection's contract.
            timeout_seconds (float): Wall-clock cap for the whole run: build, preflight and engine.
            progress_callback (ProgressCallback | None): Live per-node progress (job status).
            preflight_enabled (bool): When True (default), sweep every node's preflight() after
                build/validate and BEFORE the first spend — a provider pointed at an unreachable
                endpoint fails fast, having stored nothing.
            preflight_cache_ttl_seconds (float): TTL (seconds) for memoizing a POSITIVE preflight per
                (collection_id, blob_hash). > 0 lets a burst of documents on one warm collection skip
                re-probing every endpoint per document within the window; the first (cold) document
                still probes and only a success is cached (a failure re-probes the next document). 0
                (default) disables the cache — every run probes, as before.
            cache_hook (CacheHook | None): Optional per-run stage-cache seam. When provided, a
                cacheable root stage may be served from / stored into the cache; None runs the
                pipeline exactly as if no cache existed (a full recompute).
            egress_policy (ProviderEgressPolicy | None): The provider egress allowlist gate applied
                during preflight. When set (a non-empty allowlist) a node whose base_url host is not
                allowed is refused BEFORE the first spend; None / empty allowlist → probe every
                provider leaf as before (guard OFF).
            trace_level (TraceLevel): How much of each node's input/output the engine captures onto
                the execution record — the worker's already-clamped effective level (``shape`` by
                default: cheap inline shape summaries; ``full`` adds the object-store payload).
            resume (ResumePoint | None): A replay-from-stage start: the engine begins at its start
                node on the seeded (persisted) upstream outputs, and preflight probes only the
                downstream nodes (its positive result is cached under a replay-scoped key). None runs
                the whole graph.

        Returns:
            tuple[RunBundle, NodeExecutionRecord]: The delivery and the full execution trace.

        Raises:
            PipelineRunError: Invalid graph, failed preflight, a job timeout spent before the first
                stage, failed run, or a final output that is not the RunBundle contract — each with
                a precise message.
        """
        # 1. Build + validate BEFORE any spend — a broken collection blob never runs. The run has ONE
        #    deadline: build, preflight (its wait for a starting model server included) and the
        #    engine all share ``timeout_seconds``, so the engine's own timeout still fires first.
        started = self._clock()
        group = self._builder.build(blob)
        issues = self._validator.validate(group)
        if issues:
            details = "; ".join(
                f"[{issue.code}] {issue.location}: {issue.message}" for issue in issues
            )
            raise PipelineRunError(f"invalid pipeline graph ({len(issues)} issue(s)): {details}")

        # 2. Preflight reachability BEFORE any spend — a wrong/unreachable endpoint fails fast here,
        #    having read/stored nothing (the last honest gap the structural validator cannot cover).
        #    A warm collection's positive result is cached per (collection, blob) so a document burst
        #    does not re-probe every endpoint per document (only a success is cached — see __preflight).
        if preflight_enabled:
            await self.__preflight(
                group,
                egress_policy,
                str(contract.collection_id),
                self.__blob_hash(blob) + (f":replay:{resume.start_node_id}" if resume else ""),
                preflight_cache_ttl_seconds,
                startup_wait_budget_seconds=timeout_seconds - (self._clock() - started),
                scope=resume.downstream_ids if resume else None,
            )
        engine_timeout = self.__remaining(timeout_seconds, started)

        # 3. A FRESH run input per job — the run MUTATES what it carries (the ir, by design).
        run_input = {"source": source, "contract": contract}

        # 4. Execute under the wall-clock cap. A FRESH engine per run carries this run's effective
        #    trace level (per-collection, clamped by the operator ceiling) — the engine is stateless
        #    beyond that level, so building one here (not at __init__) is free.
        self.logger.info(f"Running ingestion pipeline '{group.id}' for '{source.filename}'")
        engine = FlowEngine(trace_level=trace_level)
        output, record = await engine.execute(
            group,
            run_input,
            timeout_seconds=engine_timeout,
            progress_callback=progress_callback,
            cache_hook=cache_hook,
            resume=resume,
        )

        # 4. A failed run surfaces the engine's error, verbatim — and the structured breadcrumb (the
        #    deepest failing node + its fan-out item) so the worker persists WHERE it died, not just why.
        if output is None:
            breadcrumb = FailureBreadcrumb.from_record(record)
            reason = (
                breadcrumb.reason
                if breadcrumb is not None
                else (record.error.message if record.error else "see the execution record")
            )
            # Carry the PARTIAL record out on the exception (the engine returned the full tree it
            # built up to the failing node): the worker persists it so a FAILED job's trace shows
            # the same nested tree a success gets, not just the live root rows.
            raise PipelineRunError(
                f"pipeline run failed: {reason}", breadcrumb=breadcrumb, record=record
            )

        # 5. The OUTPUT CONTRACT: the final node must deliver the RunBundle.
        bundle = getattr(output, "bundle", None)
        if not isinstance(bundle, RunBundle):
            raise PipelineRunError(
                f"the pipeline's final node produced '{type(output).__name__}' — an ingestion "
                f"pipeline must end on a deliver/bundle node producing a RunBundle",
                record=record,
            )

        # 6. ZERO-CHUNK DELIVERY is NOT a failure — it is a SUCCESS-with-warning the worker branches on.
        #    Reaching this point means the whole graph ran to completion (``output`` is not None): every
        #    FAIL-policy node succeeded, so a real upstream FAILURE (parse exception, an item failing a
        #    ForEach, …) never gets here — it already returned ``output is None`` above and raised. The
        #    only ways to arrive with zero chunks are therefore benign "clean run, empty content" cases:
        #    a genuinely content-free input (an image-only PDF with OCR off, a blank scanned page), or a
        #    fail-soft degrade (SKIP-policy OCR that dropped every page) — the document ran fine, it just
        #    has nothing retrievable. The runner stays PURE and does not decide the outcome: it returns
        #    the bundle as-is and lets the worker detect ``not bundle.chunks`` to persist the document
        #    DONE with a visible "0 chunks" warning (an operator can then enable OCR / fix the source and
        #    reingest). Keyed on chunks, NOT vectors: an embed stage legitimately yields zero vectors for
        #    an all-furniture document (embed keeps only enabled chunks) and a pipeline with no embed
        #    stage yields none by design — neither is even a warning.
        vector_sets = len(bundle.embeddings.items) if bundle.embeddings else 0
        self.logger.info(
            f"Run delivered: {len(bundle.chunks)} chunk(s), "
            f"{vector_sets} vector set(s), {bundle.ingest.page_count} page(s)"
        )
        return bundle, record


__all__ = ["PipelineRunner", "PipelineRunError"]
