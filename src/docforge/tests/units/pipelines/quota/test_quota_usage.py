# ====== Code Summary ======
# QuotaUsage: tokens counted against a provider's token limits, cached prompt tokens weighing a fifth
# (the documented example: 1 000 prompt of which 800 cached + 200 generated = 560), and impossible
# counts refused.

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import QuotaUsage


def test_the_documented_cached_token_example() -> None:
    assert (
        QuotaUsage(prompt_tokens=1000, completion_tokens=200, cached_tokens=800).counted_tokens
        == 560
    )


@pytest.mark.parametrize(
    ("prompt", "completion", "cached", "counted"),
    [
        (100, 50, 0, 150),
        (0, 0, 0, 0),
        (3, 0, 3, 1),  # 0.6 rounds up
        (2, 0, 2, 0),  # 0.4 rounds down
        (10, 5, 10, 7),
    ],
)
def test_counted_tokens(prompt: int, completion: int, cached: int, counted: int) -> None:
    assert QuotaUsage(prompt, completion, cached).counted_tokens == counted


@pytest.mark.parametrize(("prompt", "completion", "cached"), [(-1, 0, 0), (0, -1, 0), (5, 0, 6)])
def test_impossible_counts_are_refused(prompt: int, completion: int, cached: int) -> None:
    with pytest.raises(ValueError):
        QuotaUsage(prompt, completion, cached)
