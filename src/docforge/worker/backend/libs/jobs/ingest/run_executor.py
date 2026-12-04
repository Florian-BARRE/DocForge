# ====== Code Summary ======
# RunExecutor — the "run the pipeline" step shared by the full run and the replay run: the live
# progress chain (JobProgressRecorder wrapped by the cooperative-cancel CancellationGuard), the
# stage-cache hook (built only when the cache is enabled AND the run is not a forced full recompute),
# the job's resume memo (opened when the cache is enabled, forced runs included: it is scoped to the
# job) and the PipelineRunner call with the worker's preflight / egress / trace settings. A full run
# hands the cache hook, a replay hands the resume point and a memo-only hook (no stage cache).

# ====== Standard Library Imports ======
import uuid
from collections.abc import Callable
from typing import Any

# ====== Internal Project Imports ======
from shared_libs.pipelines.engine import TraceLevel
from shared_libs.pipelines.ingest.estimate import RateTable
from shared_libs.public_models import CollectionContract, SourceDocument

# ====== Local Project Imports ======
from ..cancellation import CancellationGuard
from ..progress import JobProgressRecorder
from .ingest_services import IngestServices


class RunExecutor:
    """Build the progress chain / cache hook and run the PipelineRunner."""

    def __init__(
        self,
        services: IngestServices,
        cache_hook_factory: Callable[..., Any] | None,
        memo_factory: Callable[..., Any] | None = None,
        run_hook_factory: Callable[..., Any] | None = None,
    ) -> None:
        """
        Args:
            services (IngestServices): The run's services (runner, settings, logger, database).
            cache_hook_factory (Callable[..., Any] | None): ``StageCacheHook`` — called as
                ``(blob, collection_id, doc_uuid, database)`` to build the stage-cache hook.
            memo_factory (Callable[..., Any] | None): ``RunMemo`` — the job's resume memo; None
                (a caller without one) keeps no memo.
            run_hook_factory (Callable[..., Any] | None): ``RunCacheHook`` — called as
                ``(stage_hook_or_None, memo)`` to hand the engine both seams.
        """
        self._services = services
        self._cache_hook_factory = cache_hook_factory
        self._memo_factory = memo_factory
        self._run_hook_factory = run_hook_factory

    @staticmethod
    def root_ids(blob: dict) -> list[str]:
        """The blob's top-level node ids (the traced stage boundaries)."""
        return [node.get("id", "") for node in blob.get("nodes", [])]

    @staticmethod
    def guarded_progress(
        job_id: uuid.UUID, blob: dict, collection: Any, planned_ids: list[str]
    ) -> CancellationGuard:
        """
        Build the live-progress callback: the recorder keeps the job row current (START = stage
        running now, END = percentage + one trace row) — root nodes only — and the guard re-reads the
        job's cancel flag at each root-stage boundary, raising JobCancelledError between nodes.

        The denominator is the PLANNED (happy-path) subset — escalation/fallback stages that run only
        on a bad outcome are excluded so the percentage is not understated by never-run nodes;
        ``root_ids`` stays every top-level id so a step that DOES run is still traced. The meter
        prices against the collection's EFFECTIVE rates (canonical defaults folded with its
        per-collection overrides) — the SAME numbers the pre-hoc estimator used.

        Args:
            job_id (uuid.UUID): The job row driving the lifecycle.
            blob (dict): The normalized pipeline blob.
            collection (Any): The collection row (``estimate_overrides``).
            planned_ids (list[str]): The root stage ids that count toward the percentage.

        Returns:
            CancellationGuard: The progress callback to hand the runner.
        """
        root_ids = RunExecutor.root_ids(blob)
        rates = RateTable.from_overrides(collection.estimate_overrides)
        recorder = JobProgressRecorder(job_id, root_ids, planned_ids, rates)
        return CancellationGuard(job_id, root_ids, recorder)

    async def open_memo(
        self, job_id: uuid.UUID, doc_uuid: uuid.UUID, rehydrated: Any, wait_count: int
    ) -> Any | None:
        """
        Open the job's resume memo (and read back its last wait's), or None when the cache is off.

        Args:
            job_id (uuid.UUID): The job (the memo is scoped to it).
            doc_uuid (uuid.UUID): Its document.
            rehydrated (Any): The rehydrated job (its document's collection, its normalised blob).
            wait_count (int): How many times the job waited before this run.

        Returns:
            Any | None: The ``RunMemo``, loaded; None without the cache or a memo factory.
        """
        if not self._services.settings.cache_enabled or self._memo_factory is None:
            return None
        memo = self._memo_factory(
            self._services.database,
            job_id=job_id,
            collection_id=rehydrated.document.collection_id,
            document_id=doc_uuid,
            blob=rehydrated.blob,
            wait_count=wait_count,
        )
        await memo.load()
        return memo

    def build_cache_hook(
        self,
        blob: dict,
        collection_id: uuid.UUID,
        doc_uuid: uuid.UUID,
        force: bool,
        memo: Any | None = None,
    ) -> Any | None:
        """
        Build the run's cache hook, or None.

        The stage cache is attached ONLY when enabled AND this is not a forced full recompute; the
        memo rides along whenever there is one. With neither, None: the engine runs byte-for-byte as
        if the cache did not exist. A cacheable stage (parse) is served from / stored into the
        per-collection cache; the report surfaces hit/miss/stored.
        """
        stage = None
        if self._services.settings.cache_enabled and not force and self._cache_hook_factory:
            stage = self._cache_hook_factory(blob, collection_id, doc_uuid, self._services.database)
        if memo is None or self._run_hook_factory is None:
            return stage
        return self._run_hook_factory(stage, memo)

    def _base_kwargs(
        self, timeout_seconds: float, progress_callback: Any, trace_level: TraceLevel
    ) -> dict[str, Any]:
        """The runner settings both run modes share (preflight, egress policy, trace level)."""
        settings = self._services.settings
        return {
            "timeout_seconds": timeout_seconds,
            "progress_callback": progress_callback,
            "preflight_enabled": settings.preflight_enabled,
            "preflight_cache_ttl_seconds": settings.preflight_cache_ttl_seconds,
            "egress_policy": settings.egress_policy,
            "trace_level": trace_level,
        }

    async def run_full(
        self,
        blob: dict,
        source: SourceDocument,
        contract: CollectionContract,
        *,
        timeout_seconds: float,
        progress_callback: Any,
        trace_level: TraceLevel,
        cache_hook: Any | None,
        document_id: str,
    ) -> tuple[Any, Any]:
        """
        Run the whole graph on the fresh input, then log the stage-cache report when there is one.

        Args:
            blob (dict): The normalized pipeline blob.
            source (SourceDocument): The run input (filename, bytes, declared metadata).
            contract (CollectionContract): The collection contract.
            timeout_seconds (float): The wall-clock job timeout.
            progress_callback (Any): The guarded progress callback.
            trace_level (TraceLevel): The effective trace level.
            cache_hook (Any | None): The stage-cache hook (None → no cache).
            document_id (str): The document id, for the cache-report log line.

        Returns:
            tuple[Any, Any]: ``(bundle, record)`` as the runner delivers them.
        """
        bundle, record = await self._services.runner.run(
            blob,
            source,
            contract,
            **self._base_kwargs(timeout_seconds, progress_callback, trace_level),
            cache_hook=cache_hook,
        )
        if cache_hook is not None and cache_hook.report:
            self._services.logger.info(
                f"Stage cache for document {document_id}: {cache_hook.report}"
            )
        return bundle, record

    async def run_replay(
        self,
        blob: dict,
        source: SourceDocument,
        contract: CollectionContract,
        *,
        timeout_seconds: float,
        progress_callback: Any,
        trace_level: TraceLevel,
        resume: Any,
        cache_hook: Any | None = None,
    ) -> tuple[Any, Any]:
        """Run ONLY the downstream subgraph on the seeds (no stage cache: parse never runs; the
        hook, when given, carries the job's resume memo only)."""
        return await self._services.runner.run(
            blob,
            source,
            contract,
            **self._base_kwargs(timeout_seconds, progress_callback, trace_level),
            resume=resume,
            # Passed only when there is one, so a replay without a memo runs exactly as before.
            **({"cache_hook": cache_hook} if cache_hook is not None else {}),
        )


__all__ = ["RunExecutor"]
