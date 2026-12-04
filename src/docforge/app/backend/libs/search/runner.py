# ====== Code Summary ======
# SearchRunner — the app-side execution heart of the search pipeline, the search analog of the
# worker's PipelineRunner. Search runs INLINE in the API request (sub-second, no arq), so this
# lives app-side. It checks out a built + validated graph from the BuiltGraphPool (built once per
# distinct blob, then reused — fail-fast, a broken blob becomes a typed error, never an engine
# crash), binds the read-only CollectionReadPort onto the port-backed nodes — the engine does NOT
# bind, so the runner walks the built group's children and injects the capability BEFORE execution —
# runs FlowEngine.execute with the {query, filters, contract} run-input, and enforces the OUTPUT
# CONTRACT: a search pipeline must deliver a SearchResult, then returns the graph to the pool. The
# engine, builder and validator are reused verbatim. A run a node suspended (its provider's quota is
# used up, or the provider asked for a delay) cannot wait inline: it becomes a SearchQuotaExhausted
# carrying the wait's reason, end and scope.

# ====== Standard Library Imports ======
from collections.abc import Callable

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import (
    ActionNode,
    ForEach,
    Group,
    NodeExecutionRecord,
    NodeStatus,
    RunSuspended,
)
from shared_libs.pipelines.build import GroupNodeBlob, PipelineBuilder
from shared_libs.pipelines.engine import FlowEngine, TraceLevel
from shared_libs.pipelines.ingest.estimate import RateTable
from shared_libs.pipelines.search import COLLECTION_READ_CAPABILITY, CollectionReadPort
from shared_libs.pipelines.usage import UsageSummer
from shared_libs.pipelines.validation import GraphValidator
from shared_libs.public_models.search import SearchResult

# ====== Local Project Imports ======
# Imported DIRECTLY (not via the metrics package __init__) so the search import graph never drags in
# MetricsService and its QueueClient/Database imports — the emitter is a pure reader of what a run
# produced.
from ..metrics.search_emitter import SearchMetricsEmitter
from .graph_pool import BuiltGraphPool

# The error_type the encode node stamps when NO query vector axis could be produced (the shared
# embedder is saturated) — the runner keys the retryable "unavailable" mapping off it, never a
# string match on the message.
_ENCODE_UNAVAILABLE_ERROR = "QueryEncodeError"

# The error_type the engine stamps on the record when the whole run exceeds its wall-clock cap.
_TIMEOUT_ERROR = "TimeoutError"


class SearchRunError(Exception):
    """Raised when a search run cannot start (invalid graph) or did not deliver a SearchResult.

    This is the "the stored graph is wrong" failure — the router maps it to a 422. Its two
    subclasses below are the TRANSIENT, retryable failures a healthy graph can still hit under load;
    the router maps those to 503/504 instead, so a busy embedder never reads as an invalid blob.
    """


class SearchRunTimeout(SearchRunError):
    """Raised when the run exceeded its wall-clock cap (the embedder/provider is stuck).

    A retryable timeout, NOT an invalid graph — the router maps it to a 504.
    """


class SearchUnavailableError(SearchRunError):
    """Raised when the run failed because the query could not be encoded (the embedder is busy).

    A retryable outage of a healthy graph, NOT an invalid blob — the router maps it to a 503.
    """


class SearchQuotaExhausted(SearchUnavailableError):
    """Raised when a node suspended the run: the provider refuses until ``resume_at``.

    Carries the wait of the ``RunSuspended`` signal (codes and names only). The router maps it to a
    503 naming when to retry (``Retry-After``), never to the probe-classified embedder errors.
    """

    def __init__(self, signal: RunSuspended) -> None:
        """
        Args:
            signal (RunSuspended): The suspension the run ended on.
        """
        super().__init__(f"search suspended ({signal.reason.value}) until {signal.resume_at}")
        self.reason = signal.reason
        self.resume_at = signal.resume_at
        self.scope = dict(signal.scope)


class SearchRunner(LoggerClass):
    """
    Executes one search run: blob + run-input + read port in, SearchResult out.

    Stateless across runs — safe to reuse across concurrent requests (the engine keeps all
    run-scoped state in its own RunContext; the read port is bound per-run onto a freshly built
    graph, never shared between runs).
    """

    def __init__(self) -> None:
        LoggerClass.__init__(self)
        self._builder = PipelineBuilder()
        self._validator = GraphValidator()
        # Search runs INLINE in the request at TraceLevel.OFF, so it captures NO payloads — no
        # per-hop trace work is spent (the ingest worker is the only full-trace consumer). The record
        # is NOT discarded, though: per-node duration/kind/score survive OFF (they are copied off the
        # output, not payload capture), and run() reads the returned record ONCE at its boundary to
        # emit the docforge_search_* metrics before dropping it — still no payload capture is added.
        self._engine = FlowEngine(trace_level=TraceLevel.OFF)
        # The per-blob pool of built+validated graphs — builds once per distinct blob, reused across
        # requests (the read port is rebound per run, the mutable seam the pool never shares).
        self._pool = BuiltGraphPool()

    @staticmethod
    def __failed_node_reason(record: NodeExecutionRecord) -> str | None:
        """
        Find the deepest node that actually raised and format it for the run error.

        A group's own ``error`` is None — the fatal cause is a FAILED leaf nested in its children.
        Walking depth-first turns the opaque "see the execution record" into the actual node and
        message (e.g. "retrieve (hybrid): RuntimeError: ...").

        Args:
            record (NodeExecutionRecord): The run's root execution record.

        Returns:
            str | None: "node_id (kind): ErrorType: message" for the failing node, or None.
        """
        # 1. Depth-first — a nested failure is more specific than the group above it.
        for child in record.children:
            reason = SearchRunner.__failed_node_reason(child)
            if reason:
                return reason
        # 2. This node is the culprit only if it FAILED with a captured error.
        if record.status == NodeStatus.FAILED and record.error is not None:
            return f"{record.node_id} ({record.kind}): {record.error.error_type}: {record.error.message}"
        return None

    @staticmethod
    def __failed_error_type(record: NodeExecutionRecord) -> str | None:
        """
        Find the error_type of the deepest node that actually raised.

        Mirrors __failed_node_reason but returns the bare error_type so the runner can key its
        failure MAPPING off it (e.g. a QueryEncodeError → retryable "unavailable") without parsing
        a formatted message.

        Args:
            record (NodeExecutionRecord): The run's root execution record.

        Returns:
            str | None: The failing leaf's error_type, or None when nothing captured an error.
        """
        for child in record.children:
            error_type = SearchRunner.__failed_error_type(child)
            if error_type:
                return error_type
        if record.status == NodeStatus.FAILED and record.error is not None:
            return record.error.error_type
        return None

    def __bind_read_port(self, group: Group, read_port: CollectionReadPort) -> None:
        """
        Inject the read port into every action node of the built graph (recursively).

        The engine never calls bind(); the runner does it here, after build and before execute.
        Binding every action node (not just the port-backed ones) is harmless — a node that does
        not read a store simply ignores the capability — and keeps the walk trivial. The walk must
        cover the SAME node taxonomy the engine dispatches on: leaves, nested groups AND ForEach
        bodies — a port-backed node inside a ForEach (e.g. a per-sub-query retrieve) would otherwise
        run unbound and raise at first read.

        Args:
            group (Group): The built search graph.
            read_port (CollectionReadPort): The capability to inject.
        """
        # 1. Depth-first: bind leaves, recurse into nested groups and ForEach bodies (both Groups).
        for child in group.children:
            if isinstance(child, Group):
                self.__bind_read_port(child, read_port)
            elif isinstance(child, ForEach):
                self.__bind_read_port(child.body, read_port)
            elif isinstance(child, ActionNode):
                child.bind({COLLECTION_READ_CAPABILITY: read_port})

    def __build_validated(self, blob: GroupNodeBlob | dict) -> Group:
        """
        Build + structurally validate a graph BEFORE any spend — a broken blob is a typed error.

        This is the pool's miss callback: it runs once per distinct blob. An invalid blob raises a
        SearchRunError (the router maps it to a 422) rather than crashing the engine, exactly as the
        inline build did before the pool existed.

        Args:
            blob (GroupNodeBlob | dict): The search pipeline blob to build.

        Returns:
            Group: The built, validated, UNBOUND graph.

        Raises:
            SearchRunError: The blob does not build or does not structurally validate.
        """
        # 1. Build, then validate — either step surfacing a problem is the "graph is wrong" failure.
        group = self._builder.build(blob)
        issues = self._validator.validate(group)
        if issues:
            details = "; ".join(
                f"[{issue.code}] {issue.location}: {issue.message}" for issue in issues
            )
            raise SearchRunError(f"invalid search graph ({len(issues)} issue(s)): {details}")
        return group

    async def run(
        self,
        blob: GroupNodeBlob | dict,
        run_input: dict,
        read_port: CollectionReadPort,
        rates: RateTable,
        graph_key: str,
        timeout_seconds: float | None = None,
        finalize: Callable[[SearchResult], SearchResult] | None = None,
    ) -> tuple[SearchResult, tuple[int, int, float | None, int]]:
        """
        Execute one search run end to end and return its SearchResult plus its priced usage.

        Search-time LLM spend (query rewrite / HyDE) is stamped on the execution records by the query
        nodes; here it is summed over the whole tree and priced against ``rates`` so the run's cost is
        metered (and surfaced on the response) rather than being invisible.

        Args:
            blob (GroupNodeBlob | dict): The search pipeline blob (the stock default today).
            run_input (dict): The run input addressable by FromRunInput — ``{query, filters,
                contract}``.
            read_port (CollectionReadPort): The read-only capability bound onto the port-backed
                nodes (the exclusion invariant lives inside it).
            rates (RateTable): The collection's effective rate table (defaults + rate overrides) the
                usage is priced against — the SAME numbers the estimator/ingest meter use.
            graph_key (str): The blob's stable cache key — the stock default's sentinel, or a stored
                blob's content hash. Graphs built for the same key are reused across requests.
            timeout_seconds (float | None): Wall-clock cap for the whole run (None = no cap).
            finalize (Callable[[SearchResult], SearchResult] | None): An edge reshape of the final
                answer (e.g. the per-document cap) applied BEFORE the metrics are emitted, so the
                recorded hit count is what the caller receives, not the over-fetched page.

        Returns:
            tuple[SearchResult, tuple[int, int, float | None, int]]: the ranked answer, and the run's
                (prompt tokens, completion tokens, USD cost or None, priced-leaf count).

        Raises:
            SearchRunError: Invalid graph, failed run, or a final output that is not the
                SearchResult contract — each with a precise message.
        """
        # 1. Check out a built + validated graph (built once per distinct blob, then pooled). A
        #    broken blob raises here — never pooled — before any spend.
        group = self._pool.acquire(graph_key, lambda: self.__build_validated(blob))
        # Hoisted so the finally can emit metrics for EVERY path (all four failures raise inside the
        # try, so an end-of-try emission would miss them). Default outcome is "failed"; each branch
        # refines it before it raises/returns.
        record: NodeExecutionRecord | None = None
        result: SearchResult | None = None
        outcome = "failed"
        try:
            # 2. Bind the read port onto the port-backed nodes — the engine does NOT bind. This is
            #    the per-request mutable seam; binding our OWN checked-out graph keeps concurrent
            #    runs on other collections from ever seeing this port.
            self.__bind_read_port(group, read_port)

            # 3. Execute inline under the wall-clock cap.
            self.logger.info(f"Running search pipeline '{group.id}'")
            try:
                output, record = await self._engine.execute(
                    group, run_input, timeout_seconds=timeout_seconds
                )
            except RunSuspended as signal:
                # 3b. A node cannot go on before a known instant: an inline search cannot wait.
                outcome = "unavailable"
                raise SearchQuotaExhausted(signal) from None

            # 4. A failed run — DISTINGUISH the transient, retryable failures of a healthy graph from
            #    a genuine "the graph is wrong" failure, so the router never mislabels a busy embedder
            #    as an invalid blob.
            if output is None:
                reason = self.__failed_node_reason(record) or (
                    record.error.message if record.error else "see the execution record"
                )
                error_type = self.__failed_error_type(record) or (
                    record.error.error_type if record.error else None
                )
                # 4a. The whole run blew the wall-clock cap — the provider is stuck. Retryable 504.
                if error_type == _TIMEOUT_ERROR:
                    outcome = "timeout"
                    raise SearchRunTimeout(f"search run timed out: {reason}")
                # 4b. The query could not be encoded on any axis — the embedder is busy. Retryable 503.
                if error_type == _ENCODE_UNAVAILABLE_ERROR:
                    outcome = "unavailable"
                    raise SearchUnavailableError(f"search temporarily unavailable: {reason}")
                # 4c. Anything else is a genuine run failure of the graph itself.
                raise SearchRunError(f"search run failed: {reason}")

            # 5. The OUTPUT CONTRACT: the final node must deliver a SearchResult.
            result = getattr(output, "result", None)
            if not isinstance(result, SearchResult):
                raise SearchRunError(
                    f"the pipeline's final node produced '{type(output).__name__}' — a search "
                    f"pipeline must end on a deliver/hits node producing a SearchResult"
                )
            # 5b. Reshape the answer at the edge (e.g. the per-document cap) BEFORE the metrics in
            #     the finally record it — otherwise a grouped search reports its over-fetched page.
            if finalize is not None:
                result = finalize(result)
            # 6. Meter the run's paid text-gen spend (rewrite/HyDE LLM calls stamp usage on the
            #    records), priced against the collection's effective rates — search cost is surfaced.
            usage = UsageSummer.summarize(record, rates)
            outcome = "success"
            self.logger.info(f"Search delivered {len(result.hits)} hit(s)")
            return result, usage
        finally:
            # 7. Emit the per-search metrics FIRST (before releasing the graph) and best-effort:
            #    raising here would MASK the run's real exception (a precise SearchRunTimeout would
            #    become a metrics stack trace) AND skip the pool release, leaking a pooled graph.
            try:
                SearchMetricsEmitter.emit(
                    record=record,
                    result=result,
                    probe=getattr(read_port, "probe", None),
                    families=SearchMetricsEmitter.family_map(group),
                    outcome=outcome,
                )
            except Exception as exc:
                self.logger.warning(f"Search metrics emission failed (ignored): {exc}")
            # 8. Return the graph for reuse whatever the outcome — nodes keep no run-scoped state
            #    (the engine holds it all in its RunContext), so a used graph is safe to re-run.
            self._pool.release(graph_key, group)


__all__ = [
    "SearchRunner",
    "SearchRunError",
    "SearchRunTimeout",
    "SearchUnavailableError",
    "SearchQuotaExhausted",
]
