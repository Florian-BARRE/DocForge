# ====== Code Summary ======
# IngestPreflight — the worker's provider-reachability policy for an ingest graph, shared by the real
# ingestion (PipelineRunner) and the worker preview job, so a preview refuses exactly what an ingestion
# refuses: every provider leaf is swept (ReachabilitySweep, the same seam the app's collection-health
# endpoint uses) and any leaf that is unreachable, refuses its credentials (an empty key included) or
# is blocked by the egress allowlist is a failure, named; local leaves come back ``skipped`` and pass.
# It only reports: the caller decides how a failure ends its run (an error, or an ok=false preview).

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import Group
from shared_libs.pipelines.reachability import (
    ProbeStatus,
    ProviderEgressPolicy,
    ReachabilitySweep,
)

# The side stamped on the worker's ingest preflight results (it only sweeps the ingest graph).
_INGEST_SIDE = "ingest"

# Probe outcomes that do NOT fail the run: the endpoint answered (ok) or there was nothing to
# reach (a local leaf with no endpoint). Anything else aborts before the first spend.
_PASSING_STATUSES = frozenset({ProbeStatus.OK, ProbeStatus.SKIPPED})


class IngestPreflight(LoggerClass):
    """Sweeps an ingest graph's provider leaves and names the ones that would fail the run."""

    def __init__(self, sweep: ReachabilitySweep | None = None) -> None:
        """
        Args:
            sweep (ReachabilitySweep | None): The shared reachability sweep (a fresh one when None).
        """
        LoggerClass.__init__(self)
        self._sweep = sweep or ReachabilitySweep()

    async def failures(
        self,
        group: Group,
        egress_policy: ProviderEgressPolicy | None,
        startup_wait_budget_seconds: float,
        scope: frozenset[str] | None = None,
    ) -> list[str]:
        """
        Sweep the graph's provider leaves and return the failing ones, named with their reason.

        Args:
            group (Group): The built + validated pipeline graph.
            egress_policy (ProviderEgressPolicy | None): The egress allowlist gate; a disallowed
                base_url is refused (``blocked``) before the network probe. None → probe all.
            startup_wait_budget_seconds (float): How long a model server still loading may be waited
                for (each node also within its own bound).
            scope (frozenset[str] | None): Root ids whose leaves alone are probed (a replay's
                downstream stages). None sweeps the whole graph.

        Returns:
            list[str]: One ``"<node_id> (<kind>): <detail>"`` entry per failing leaf; empty = passed.
        """
        # 1. Restrict the sweep to the scoped root stages when asked (a replay never re-runs upstream).
        swept = group
        if scope is not None:
            swept = Group(f"{group.id}.replay", [c for c in group.children if c.id in scope])

        # 2. Probe every provider leaf (concurrently, capped); a starting model server is waited for.
        results = await self._sweep.sweep(
            swept,
            _INGEST_SIDE,
            egress_policy,
            startup_wait_budget_seconds=startup_wait_budget_seconds,
        )

        # 3. The policy: anything that is not ok/skipped fails the run, named with its reason.
        failures = [
            f"{result.node_id} ({result.kind}): {result.detail}"
            for result in results
            if result.status not in _PASSING_STATUSES
        ]
        if failures:
            self.logger.info(f"Preflight: {len(failures)} provider leaf(s) failed")
        return failures

    @staticmethod
    def message(failures: list[str]) -> str:
        """The one failure sentence the ingestion and the preview both report."""
        return f"preflight failed for {len(failures)} node(s) before any spend: " + "; ".join(
            failures
        )


__all__ = ["IngestPreflight"]
