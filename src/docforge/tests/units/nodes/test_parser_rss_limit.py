# ====== Code Summary ======
# The parse subprocesses' default resident-memory limit: the container budget minus a FIXED margin
# (WORKER_PARSE_RSS_MARGIN_MB, 2048 MiB by default) left to the worker, never below
# min(2048 MiB, budget / 2). Checked over several container sizes, custom margins, the floor's edges,
# a negative margin, a host without a cgroup limit (host RAM), and the -1 / 0 / n setting.

import pathlib

import pytest

from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base.subprocess import (
    ContainerMemoryBudget,
    MemoryBudget,
    ParseRssLimit,
)

_MIB = 1024 * 1024
_GIB = 1024 * _MIB


def _budget(gib: float) -> MemoryBudget:
    return MemoryBudget(total_bytes=int(gib * _GIB), source="cgroup memory.max")


@pytest.mark.parametrize(
    ("container_gib", "limit_mb"),
    [
        (2, 1024),  # 0 left after the margin: the floor, capped at half the container
        (3, 1536),  # 1024 after the margin < the floor min(2048, 1536)
        (4, 2048),  # 2048 after the margin == the floor
        (5, 3072),  # the repository's compose worker
        (8, 6144),  # the production worker
        (12, 10240),
        (16, 14336),
        (64, 63488),
    ],
)
def test_the_default_margin_over_several_container_sizes(container_gib: int, limit_mb: int) -> None:
    assert ParseRssLimit.auto_mb(_budget(container_gib)) == limit_mb


@pytest.mark.parametrize(
    ("margin_mb", "limit_mb"),
    [
        (0, 8192),  # no margin: the whole container
        (1024, 7168),
        (3072, 5120),
        (6144, 2048),  # exactly the floor
        (7000, 2048),  # past the floor: the floor wins
        (100_000, 2048),  # a margin larger than the container: still the floor
    ],
)
def test_a_custom_margin_on_an_8_gib_container(margin_mb: int, limit_mb: int) -> None:
    assert ParseRssLimit.auto_mb(_budget(8), margin_mb) == limit_mb


def test_a_budget_that_is_not_a_whole_mib_rounds_down() -> None:
    budget = MemoryBudget(total_bytes=8 * _GIB + 512 * 1024, source="cgroup memory.max")
    assert ParseRssLimit.auto_mb(budget) == 6144


def test_a_negative_margin_is_refused() -> None:
    with pytest.raises(ValueError, match="WORKER_PARSE_RSS_MARGIN_MB must be >= 0"):
        ParseRssLimit.auto_mb(_budget(8), -1)


def test_without_a_cgroup_limit_the_margin_applies_to_the_host_ram(tmp_path: pathlib.Path) -> None:
    """No memory.max (no container limit, or cgroup v1): the budget is the host's RAM."""
    budget = ContainerMemoryBudget.detect(
        cgroup_memory_max=tmp_path / "absent", total_ram_bytes=32 * _GIB
    )

    assert budget.source == "host RAM"
    assert ParseRssLimit.from_setting(ParseRssLimit.AUTO, budget) == 32768 - 2048


def test_auto_off_and_an_explicit_limit() -> None:
    """-1 = auto (with the given margin), 0 = watchdog off, n = n MiB whatever the margin."""
    budget = _budget(8)
    assert ParseRssLimit.from_setting(-1, budget) == 6144
    assert ParseRssLimit.from_setting(-1, budget, margin_mb=1024) == 7168
    assert ParseRssLimit.from_setting(0, budget) == 0
    assert ParseRssLimit.from_setting(6000, budget, margin_mb=4096) == 6000
