# ====== Code Summary ======
# ReachabilitySweep — the ONE public, reusable reachability prober over a BUILT graph. Given a graph
# (or a flat set of action leaves) it walks the same node taxonomy the engine dispatches on —
# recursing groups and ForEach bodies — runs each provider leaf's preflight() under a short per-probe
# cap, and projects the outcome onto a ProviderProbeResult (ok / unreachable / auth_failed / skipped)
# with a latency and a human detail on failure. It is the single seam behind BOTH the worker's
# fail-fast ingest preflight (which raises on any failure) and the app's on-demand collection-health
# endpoint (which serialises the structured results). EVERY endpoint a leaf reaches (its base_url, or
# each one a multi-endpoint leaf lists via probe_endpoints()) is gated by the egress allowlist before
# any probe. It runs OUTSIDE nodes — a node stays pure, the sweep only calls node.preflight() and the
# config-derived probe_endpoints(). No DB/S3, no engine execution. A caller may opt in to WAIT for a
# model server whose preflight reports "loading" by giving a wait budget (the worker's ingest preflight
# gives what is left of the job's timeout; the on-demand health call gives none and answers at once),
# each node waiting at most min(its startup_wait_seconds(), that budget).

# ====== Standard Library Imports ======
import asyncio
from time import perf_counter

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.observability import ConfigDumpHelpers
from shared_libs.pipelines.base import ActionNode, ForEach, Group
from shared_libs.pipelines.nodes.model_server import ModelServerStartup
from shared_libs.pipelines.nodes.openai_compat import (
    EndpointAuthError,
    EndpointReachability,
    EndpointUnreachableError,
)
from shared_libs.pipelines.registry import NodeRegistry

# ====== Local Project Imports ======
from .egress_policy import ProviderEgressPolicy
from .result import ProviderProbeResult
from .status import ProbeStatus

# The outer per-probe cap is DERIVED from each node's own preflight budget (its
# ``preflight_timeout_seconds`` × the probe's retries) plus this slack, so it always sits ABOVE the
# probe's internal budget — the pre-fix bug was a fixed 5 s outer cap firing BEFORE the node's 10 s
# probe, defeating its retries. An absolute ceiling still guards against a pathological config so one
# hung endpoint cannot stall the concurrent sweep.
_PROBE_MARGIN_SECONDS = 2.0
_PROBE_CEILING_SECONDS = 60.0


class ReachabilitySweep(LoggerClass):
    """
    Probes every provider-hosted action leaf of a built graph for reachability + credentials.

    Stateless across sweeps — safe to share. It never mutates the graph nor spends a real call:
    it only invokes each leaf's ``preflight()`` (a cheap endpoint GET) and records the outcome.
    """

    def __init__(self) -> None:
        LoggerClass.__init__(self)

    @staticmethod
    def __detail(exc: Exception) -> str:
        """Format an exception into a compact, human-readable probe detail.

        Any ``scheme://user:pass@host`` userinfo the exception echoes (a credential-bearing
        ``base_url`` surfaced in an auth/transport failure) is redacted before the detail is
        serialised onto the probe result — the rest of the message is preserved for diagnostics.
        """
        return ConfigDumpHelpers.redact_text(f"{type(exc).__name__}: {exc}")

    @staticmethod
    def __probe_cap(node: ActionNode) -> float:
        """The outer wait_for for one node: above its own probe budget, under the absolute ceiling.

        Sized from the node's configured ``preflight_timeout_seconds`` so the probe's internal
        retries always finish before this cap fires; a node probing several endpoints declares its
        whole budget (``preflight_budget_seconds``); a node without either falls back to the probe's
        default budget. Clamped to the ceiling so a huge config cannot stall the sweep.
        """
        declared = getattr(node, "preflight_budget_seconds", None)
        if callable(declared):
            budget = declared()
        else:
            timeout = getattr(node.config, "preflight_timeout_seconds", None)
            budget = (
                EndpointReachability.budget(timeout) if timeout else EndpointReachability.budget()
            )
        return min(budget + _PROBE_MARGIN_SECONDS, _PROBE_CEILING_SECONDS)

    @staticmethod
    def __startup_wait(node: ActionNode) -> float:
        """How long the node lets a caller wait for its STARTING model server (0 when it has none)."""
        declared = getattr(node, "startup_wait_seconds", None)
        return float(declared()) if callable(declared) else 0.0

    async def __preflight(self, node: ActionNode, startup_wait_budget_seconds: float) -> None:
        """Run the node's preflight under its cap; within a budget, wait out a "loading" answer.

        The wait polls the same capped preflight, bounded by the node's ``startup_wait_seconds()``
        and by the caller's budget, whichever is smaller; any other failure (refused, unhealthy,
        auth) still raises at once, so a wrong URL fails fast.
        """
        cap = self.__probe_cap(node)

        async def _once() -> None:
            await asyncio.wait_for(node.preflight(), timeout=cap)

        node_wait = self.__startup_wait(node)
        wait = min(node_wait, startup_wait_budget_seconds)
        if wait <= 0:
            await _once()
            return
        await ModelServerStartup.poll(
            _once,
            node_kind=node.KIND,
            wait_seconds=wait,
            tolerate_unreachable=False,
            bound_label="cold_start_wait_seconds" if wait == node_wait else "the job timeout",
        )

    @staticmethod
    def __endpoints(node: ActionNode) -> list[str | None]:
        """EVERY endpoint the node's preflight (and run) reaches — the egress surface to gate.

        A node calling several endpoints (the embed dense/sparse slots) lists them itself via
        ``probe_endpoints()`` (empty = in-process only); any other node calls its ``base_url``.
        """
        declared = getattr(node, "probe_endpoints", None)
        if callable(declared):
            return list(declared())
        return [getattr(node.config, "base_url", None)]

    async def __probe(
        self,
        node: ActionNode,
        side: str,
        policy: ProviderEgressPolicy | None,
        startup_wait_budget_seconds: float = 0.0,
    ) -> ProviderProbeResult:
        """
        Probe one action leaf, projecting its preflight() outcome onto a ProviderProbeResult.

        Mapping: no preflight override → ``skipped`` (a local leaf, nothing to reach); an endpoint
        refused by the egress allowlist → ``blocked`` (refused WITHOUT any network probe); a rejected
        credential (EndpointAuthError) → ``auth_failed``; a transport failure or per-probe timeout
        (EndpointUnreachableError / TimeoutError) → ``unreachable``; any other preflight exception
        → ``unreachable`` (the endpoint is not usable before spend); success → ``ok``.

        Args:
            node (ActionNode): The built action leaf to probe.
            side (str): Which pipeline it belongs to ('ingest' or 'search'), stamped on the result.
            policy (ProviderEgressPolicy | None): The egress allowlist gate. When set and the node's
                endpoint host is not allowed, the leaf is reported ``blocked`` and NEVER probed —
                the guard that stops the sweep being a network scanner. None / empty → probe as usual.
            startup_wait_budget_seconds (float): How long a model server answering "loading" may
                be waited for (the worker's ingest preflight: what is left of the job's timeout),
                never longer than the node's ``startup_wait_seconds()``. 0 answers at once.

        Returns:
            ProviderProbeResult: The structured outcome for this leaf.
        """
        family = NodeRegistry.family_of(type(node))
        # The provider's base URLs are normally secret-free (the api_key is a separate config field) —
        # surface them so a health dashboard can name WHICH endpoint each stage points at. Still redact
        # any ``scheme://user:pass@host`` userinfo an operator may have embedded in them, so a
        # credential-bearing base_url never leaks through the endpoint field or the blocked detail.
        raw_endpoints = self.__endpoints(node)
        shown = [ConfigDumpHelpers.redact_text(url) for url in raw_endpoints if url]
        endpoint = ", ".join(shown) if shown else None

        # 1. A leaf with no preflight override — or whose endpoints are all in-process — has no
        #    endpoint to reach: nothing to probe.
        if not self.probes_endpoint(node) or not raw_endpoints:
            return ProviderProbeResult(
                node_id=node.id,
                kind=node.KIND,
                family=family,
                side=side,
                status=ProbeStatus.SKIPPED,
            )

        # 2. Egress gate: a provider with ANY endpoint whose host is not on the operator's allowlist
        #    is REFUSED here, before the network probe — so this seam can never be turned into a
        #    host/port scanner (a second slot endpoint cannot ride along an allowed first one). The
        #    allowlist matches on the RAW url (host parsing needs the intact authority); only the
        #    surfaced endpoints are the redacted form.
        refused = [
            url for url in raw_endpoints if policy is not None and not policy.is_allowed(url)
        ]
        if refused:
            shown_refused = ", ".join(
                repr(ConfigDumpHelpers.redact_text(url)) if url else repr(url) for url in refused
            )
            return ProviderProbeResult(
                node_id=node.id,
                kind=node.KIND,
                family=family,
                side=side,
                status=ProbeStatus.BLOCKED,
                endpoint=endpoint,
                detail=(
                    f"endpoint host is not on the provider egress allowlist "
                    f"(base_url={shown_refused}) — refused without probing"
                ),
            )

        # 3. Run the provider's own preflight under a short cap; time the round-trip either way.
        start = perf_counter()
        status, detail = ProbeStatus.OK, None
        try:
            await self.__preflight(node, startup_wait_budget_seconds)
        except EndpointAuthError as exc:
            status, detail = ProbeStatus.AUTH_FAILED, self.__detail(exc)
        except (EndpointUnreachableError, TimeoutError) as exc:
            status, detail = ProbeStatus.UNREACHABLE, self.__detail(exc)
        except Exception as exc:  # noqa: BLE001 — any preflight failure = not usable before spend.
            status, detail = ProbeStatus.UNREACHABLE, self.__detail(exc)
        latency_ms = int((perf_counter() - start) * 1000)

        # 4. Assemble the structured record (detail only on a non-ok outcome).
        return ProviderProbeResult(
            node_id=node.id,
            kind=node.KIND,
            family=family,
            side=side,
            status=status,
            endpoint=endpoint,
            detail=detail,
            latency_ms=latency_ms,
        )

    @staticmethod
    def probes_endpoint(node: ActionNode) -> bool:
        """
        Whether a leaf reaches an endpoint — i.e. it overrides the no-op ``ActionNode.preflight``.

        Args:
            node (ActionNode): The action leaf to test.

        Returns:
            bool: True when the node has a provider preflight to run (a provider-hosted leaf).
        """
        return type(node).preflight is not ActionNode.preflight

    @staticmethod
    def collect_leaves(group: Group) -> list[ActionNode]:
        """
        Collect every ActionNode in a built graph, recursing groups and ForEach bodies.

        Walks the SAME node taxonomy the engine dispatches on, so a provider nested inside a
        ForEach (e.g. a per-page VLM) is probed too — otherwise its unreachable endpoint would
        only surface mid-run.

        Args:
            group (Group): The built graph (or a nested sub-graph).

        Returns:
            list[ActionNode]: Every action leaf reachable from this group.
        """
        leaves: list[ActionNode] = []
        for child in group.children:
            if isinstance(child, Group):
                leaves.extend(ReachabilitySweep.collect_leaves(child))
            elif isinstance(child, ForEach):
                leaves.extend(ReachabilitySweep.collect_leaves(child.body))
            elif isinstance(child, ActionNode):
                leaves.append(child)
        return leaves

    async def probe_nodes(
        self,
        nodes: list[ActionNode],
        side: str,
        policy: ProviderEgressPolicy | None = None,
        *,
        startup_wait_budget_seconds: float = 0.0,
    ) -> list[ProviderProbeResult]:
        """
        Probe a flat set of action leaves concurrently, one result per leaf.

        Args:
            nodes (list[ActionNode]): The action leaves to probe.
            side (str): Which pipeline they belong to ('ingest' or 'search'), stamped on results.
            policy (ProviderEgressPolicy | None): The egress allowlist gate applied to each provider
                leaf; a disallowed host is reported ``blocked`` and never probed. None → probe all.
            startup_wait_budget_seconds (float): The wait for a loading model server (``__probe``).

        Returns:
            list[ProviderProbeResult]: One outcome per leaf, in the input order.
        """
        if not nodes:
            return []
        return list(
            await asyncio.gather(
                *(self.__probe(node, side, policy, startup_wait_budget_seconds) for node in nodes)
            )
        )

    async def sweep(
        self,
        group: Group,
        side: str,
        policy: ProviderEgressPolicy | None = None,
        *,
        startup_wait_budget_seconds: float = 0.0,
    ) -> list[ProviderProbeResult]:
        """
        Sweep every action leaf of a built graph — provider leaves probed, local leaves skipped.

        Args:
            group (Group): The built + validated graph to sweep.
            side (str): Which pipeline it is ('ingest' or 'search'), stamped on every result.
            policy (ProviderEgressPolicy | None): The egress allowlist gate; a leaf whose endpoint
                host is not allowed comes back ``blocked`` (refused without a network probe). None →
                probe every provider leaf as before.
            startup_wait_budget_seconds (float): The wait for a loading model server (``__probe``).

        Returns:
            list[ProviderProbeResult]: One outcome per action leaf reachable from the graph.
        """
        return await self.probe_nodes(
            self.collect_leaves(group),
            side,
            policy,
            startup_wait_budget_seconds=startup_wait_budget_seconds,
        )


__all__ = ["ReachabilitySweep"]
