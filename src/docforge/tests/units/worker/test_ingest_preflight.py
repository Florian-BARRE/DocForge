# ====== Code Summary ======
# IngestPreflight — the one provider-sweep policy the ingestion and the worker preview share: ok and
# skipped leaves pass; unreachable, auth-failed (an empty key included), blocked and not-configured
# leaves are named failures; a scope restricts the sweep to the given root stages.

# ====== Standard Library Imports ======
import asyncio
from types import SimpleNamespace

# ====== Internal Project Imports ======
from runner.ingest_preflight import IngestPreflight

from shared_libs.pipelines.base import Group
from shared_libs.pipelines.reachability import ProbeStatus


class _FakeSweep:
    """A sweep double returning canned results and recording the group it was given."""

    def __init__(self, statuses: list[ProbeStatus]) -> None:
        self.groups: list[Group] = []
        self._results = [
            SimpleNamespace(node_id=f"n{i}", kind="k", status=status, detail=status.value)
            for i, status in enumerate(statuses)
        ]

    async def sweep(self, group, side, egress_policy, *, startup_wait_budget_seconds):  # noqa: ANN001
        self.groups.append(group)
        return self._results


def _group() -> Group:
    return Group("root", [Group("parse", []), Group("embed", [])])


def test_only_ok_and_skipped_leaves_pass() -> None:
    sweep = _FakeSweep(
        [
            ProbeStatus.OK,
            ProbeStatus.SKIPPED,
            ProbeStatus.AUTH_FAILED,
            ProbeStatus.UNREACHABLE,
            ProbeStatus.BLOCKED,
        ]
    )

    failures = asyncio.run(IngestPreflight(sweep).failures(_group(), None, 60.0))

    assert failures == ["n2 (k): auth_failed", "n3 (k): unreachable", "n4 (k): blocked"]
    message = IngestPreflight.message(failures)
    assert message.startswith("preflight failed for 3 node(s) before any spend: n2 (k)")


def test_a_scope_sweeps_only_its_root_stages() -> None:
    sweep = _FakeSweep([ProbeStatus.OK])

    asyncio.run(IngestPreflight(sweep).failures(_group(), None, 60.0, scope=frozenset({"embed"})))

    assert [child.id for child in sweep.groups[0].children] == ["embed"]
