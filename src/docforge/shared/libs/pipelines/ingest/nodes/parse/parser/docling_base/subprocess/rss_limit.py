# ====== Code Summary ======
# ParseRssLimit — the deployment-wide RESIDENT-memory limit the parent's watchdog enforces on the
# docling/granite parse subprocesses. Unlike RLIMIT_AS (virtual, which torch/onnx over-reserve), RSS
# tracks what the kernel OOM-killer actually counts, so a sane default can ship ON. The worker edge
# resolves WORKER_PARSE_RSS_LIMIT_MB at startup (-1 = auto, 0 = off, >0 = explicit MiB) and installs it
# here; a node resolves "collection parse_rss_limit_mb, else this default". Pure: the shared lib never
# reads worker config.
#
# Auto default = the memory budget (cgroup v2 memory.max, else host RAM) minus a FIXED margin
# (WORKER_PARSE_RSS_MARGIN_MB) left to the worker process and its other concurrent job. A fixed margin,
# not a percentage: what the worker itself needs does not grow with the container, so a percentage
# wasted gigabytes on a large container and left too little on a small one. The result never drops
# below a floor the child can load its models under (2 GiB), itself capped at half the budget so a
# small container still keeps half of it for the worker.

# ====== Local Project Imports ======
from .container_memory import MemoryBudget

_MIB = 1024 * 1024


class ParseRssLimit:
    """Process-wide default RSS limit (MiB) applied when a node's ``parse_rss_limit_mb`` is 0."""

    # The default margin (MiB) left to the worker: ~0.9 GiB at rest + the other concurrent job
    # (WORKER_CONCURRENCY=2) + transient headroom. 8 GiB container -> 6144 MiB limit.
    DEFAULT_MARGIN_MB: int = 2048
    # The least the parse subprocesses get (MiB): one 200-dpi scanned page peaks at 1.9-2.2 GiB with
    # the models loaded, so a lower limit would kill every parse.
    FLOOR_MB: int = 2048
    # The WORKER_PARSE_RSS_LIMIT_MB sentinel that asks for the auto-derived default.
    AUTO: int = -1

    _default_mb: int = 0

    @classmethod
    def auto_mb(cls, budget: MemoryBudget, margin_mb: int = DEFAULT_MARGIN_MB) -> int:
        """
        The auto-derived limit for a memory budget.

        Args:
            budget (MemoryBudget): The detected container/host memory budget.
            margin_mb (int): The fixed margin (MiB) left to the worker process.

        Returns:
            int: ``max(budget - margin, min(2048, budget / 2))`` in MiB.

        Raises:
            ValueError: The margin is negative.
        """
        if margin_mb < 0:
            raise ValueError(f"WORKER_PARSE_RSS_MARGIN_MB must be >= 0, got {margin_mb}")
        budget_mb = budget.total_bytes // _MIB
        floor_mb = min(cls.FLOOR_MB, budget_mb // 2)
        return max(budget_mb - margin_mb, floor_mb)

    @classmethod
    def from_setting(
        cls, setting_mb: int, budget: MemoryBudget, margin_mb: int = DEFAULT_MARGIN_MB
    ) -> int:
        """
        Turn the WORKER_PARSE_RSS_LIMIT_MB setting into an effective limit.

        Args:
            setting_mb (int): -1 (auto), 0 (watchdog off) or an explicit limit in MiB.
            budget (MemoryBudget): The detected budget the auto mode derives from.
            margin_mb (int): The fixed margin (MiB) the auto mode leaves to the worker.

        Returns:
            int: The effective deployment limit in MiB (0 = off).

        Raises:
            ValueError: The margin is negative.
        """
        if setting_mb == cls.AUTO:
            return cls.auto_mb(budget, margin_mb)
        return max(0, int(setting_mb))

    @classmethod
    def install(cls, limit_mb: int) -> None:
        """Set the deployment default (worker startup). 0 = watchdog off."""
        cls._default_mb = max(0, int(limit_mb))

    @classmethod
    def resolve(cls, configured_mb: int) -> int:
        """
        The effective RSS limit for one parse.

        Args:
            configured_mb (int): The node's ``parse_rss_limit_mb`` (0 = unset).

        Returns:
            int: ``configured_mb`` when set (a collection can always override), else the default.
        """
        return configured_mb if configured_mb > 0 else cls._default_mb


__all__ = ["ParseRssLimit"]
