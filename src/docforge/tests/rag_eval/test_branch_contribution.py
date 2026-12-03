# ====== Code Summary ======
# The branch-contribution reader turns two Prometheus scrapes into the mean dense/sparse share of the
# searches run between them — pure, no stack. Run with:
# `uv run python -m pytest tests/rag_eval/test_branch_contribution.py`.

from tests.rag_eval.branch_contribution import BranchContributionReader


def _scrape(count: int, both: float, dense: float, sparse: float) -> str:
    """A scrape of the histogram's _sum/_count samples, among unrelated series."""
    metric = "docforge_search_branch_contribution_ratio"
    lines = ["# HELP unrelated a series the reader must ignore", "unrelated_total 7.0"]
    for branch, total in (("both", both), ("dense_only", dense), ("sparse_only", sparse)):
        lines.append(f'{metric}_bucket{{branch="{branch}",le="0.5"}} {count}.0')
        lines.append(f'{metric}_sum{{branch="{branch}"}} {total}')
        lines.append(f'{metric}_count{{branch="{branch}"}} {count}.0')
    return "\n".join(lines)


def test_the_run_is_the_delta_between_two_scrapes() -> None:
    before = _scrape(count=10, both=5.0, dense=3.0, sparse=2.0)
    after = _scrape(count=14, both=7.0, dense=4.0, sparse=3.0)

    contribution = BranchContributionReader.between(before, after)

    assert contribution is not None
    assert contribution.searches == 4
    assert (contribution.both, contribution.dense_only, contribution.sparse_only) == (
        0.5,
        0.25,
        0.25,
    )


def test_a_first_scrape_without_the_histogram_counts_from_zero() -> None:
    contribution = BranchContributionReader.between("", _scrape(2, 1.0, 0.6, 0.4))

    assert contribution is not None
    assert contribution.searches == 2
    assert contribution.both == 0.5


def test_no_new_observation_is_not_a_measure() -> None:
    scrape = _scrape(count=3, both=1.0, dense=1.0, sparse=1.0)

    assert BranchContributionReader.between(scrape, scrape) is None
    assert BranchContributionReader.between("", "unrelated_total 1.0") is None
