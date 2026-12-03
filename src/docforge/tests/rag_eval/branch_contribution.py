# ====== Code Summary ======
# Reads the dense/sparse branch contribution out of the API's Prometheus exposition. With the
# retrieve node's `measure_branch_contribution` on, every hybrid search observes, per branch label
# (both / dense_only / sparse_only), the share of the fused candidate pool that branch alone (or
# both) supplied, into the histogram `docforge_search_branch_contribution_ratio`. The histogram is
# cumulative and process-wide, so a run is measured as the DELTA of its `_sum` and `_count` between a
# scrape before and a scrape after: mean share = delta sum / delta count. Pure parsing, no I/O.

# ====== Standard Library Imports ======
import re
from dataclasses import dataclass

_METRIC = "docforge_search_branch_contribution_ratio"
_BRANCHES = ("both", "dense_only", "sparse_only")
# One sample line: `<metric>_<sum|count>{...branch="<label>"...} <value>`.
_SAMPLE = re.compile(rf'^{_METRIC}_(sum|count)\{{[^}}]*branch="(\w+)"[^}}]*\}} (\S+)$')


@dataclass(frozen=True)
class BranchContribution:
    """
    The mean share of the fused candidate pool per branch over one run of searches.

    Attributes:
        both (float): Mean share found by BOTH the dense and the sparse branch.
        dense_only (float): Mean share found by the dense branch alone.
        sparse_only (float): Mean share found by the sparse branch alone.
        searches (int): How many searches were measured (the histogram count delta).
    """

    both: float
    dense_only: float
    sparse_only: float
    searches: int


class BranchContributionReader:
    """Turns two Prometheus scrapes into the branch contribution of the searches run between them."""

    @staticmethod
    def snapshot(exposition: str) -> dict[tuple[str, str], float]:
        """
        Pick the histogram's ``_sum`` and ``_count`` samples out of a scrape.

        Args:
            exposition (str): The Prometheus text exposition.

        Returns:
            dict[tuple[str, str], float]: ``{(branch, "sum"|"count"): value}``; empty when the
                histogram has no sample yet.
        """
        values: dict[tuple[str, str], float] = {}
        for line in exposition.splitlines():
            match = _SAMPLE.match(line.strip())
            if match:
                kind, branch, value = match.groups()
                values[(branch, kind)] = float(value)
        return values

    @classmethod
    def between(cls, before: str, after: str) -> BranchContribution | None:
        """
        The branch contribution of the searches observed between two scrapes.

        Args:
            before (str): The scrape taken before the run.
            after (str): The scrape taken after the run.

        Returns:
            BranchContribution | None: The mean shares, or None when no search was measured in
                between (the knob is off, every probe failed, or another process served them).
        """
        # 1. Deltas per branch; the count is the same for the three labels (one observation each).
        start, end = cls.snapshot(before), cls.snapshot(after)
        searches = int(end.get(("both", "count"), 0.0) - start.get(("both", "count"), 0.0))
        if searches <= 0:
            return None
        # 2. Mean share = summed shares added during the run / searches measured during the run.
        means = {
            branch: (end.get((branch, "sum"), 0.0) - start.get((branch, "sum"), 0.0)) / searches
            for branch in _BRANCHES
        }
        return BranchContribution(searches=searches, **means)


__all__ = ["BranchContribution", "BranchContributionReader"]
