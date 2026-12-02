# ====== Code Summary ======
# RateLimitHeaders: the documented example (requests over the minute, tokens over the day, read
# independently), case-insensitive names, absent dimensions (no limit), malformed values (unknown
# dimension, never a guess), the window inferred from the reset delay, and Retry-After alongside.

# ====== Standard Library Imports ======
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import httpx
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    QuotaDimension,
    QuotaWindow,
    RateLimitHeaders,
    RateLimitWindow,
)

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)

# The example block of the provider's public quota documentation.
DOCUMENTED = {
    "x-ratelimit-limit-requests": "60",
    "x-ratelimit-remaining-requests": "59",
    "x-ratelimit-reset-requests": "49s",
    "x-ratelimit-limit-tokens": "1000000",
    "x-ratelimit-remaining-tokens": "12000",
    "x-ratelimit-reset-tokens": "5h12m30s",
}


def test_the_documented_example_reads_two_windows() -> None:
    parsed = RateLimitHeaders.parse(DOCUMENTED, NOW)
    assert parsed.requests == RateLimitWindow(QuotaDimension.REQUESTS, 60, 59, 49.0)
    assert parsed.tokens == RateLimitWindow(QuotaDimension.TOKENS, 1_000_000, 12_000, 18_750.0)
    assert parsed.requests.window is QuotaWindow.MINUTE
    assert parsed.tokens.window is QuotaWindow.DAY
    assert parsed.retry_after_seconds is None
    assert not parsed.is_empty


def test_names_match_case_insensitively_in_a_dict_and_in_httpx_headers() -> None:
    upper = {name.upper(): value for name, value in DOCUMENTED.items()}
    assert RateLimitHeaders.parse(upper, NOW) == RateLimitHeaders.parse(DOCUMENTED, NOW)
    assert RateLimitHeaders.parse(httpx.Headers(upper), NOW) == RateLimitHeaders.parse(
        DOCUMENTED, NOW
    )


def test_no_header_means_no_limit() -> None:
    parsed = RateLimitHeaders.parse({"content-type": "application/json"}, NOW)
    assert parsed == RateLimitHeaders()
    assert parsed.is_empty
    assert parsed.windows == ()


def test_a_dimension_without_headers_is_unlimited_and_the_other_still_reads() -> None:
    only_requests = {k: v for k, v in DOCUMENTED.items() if k.endswith("-requests")}
    parsed = RateLimitHeaders.parse(only_requests, NOW)
    assert parsed.tokens is None
    assert parsed.window_of(QuotaDimension.TOKENS) is None
    assert parsed.window_of(QuotaDimension.REQUESTS) == parsed.requests
    assert parsed.windows == (parsed.requests,)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("x-ratelimit-limit-tokens", "lots"),
        ("x-ratelimit-remaining-tokens", "-1"),
        ("x-ratelimit-remaining-tokens", "12.5"),
        ("x-ratelimit-reset-tokens", "tomorrow"),
        ("x-ratelimit-limit-tokens", "١٠"),  # non-ASCII digits are not a count
    ],
)
def test_a_malformed_value_makes_only_its_dimension_unknown(name: str, value: str) -> None:
    parsed = RateLimitHeaders.parse({**DOCUMENTED, name: value}, NOW)
    assert parsed.tokens is None
    assert parsed.requests is not None


def test_a_partial_dimension_is_unknown() -> None:
    headers = dict(DOCUMENTED)
    del headers["x-ratelimit-reset-tokens"]
    assert RateLimitHeaders.parse(headers, NOW).tokens is None


def test_retry_after_is_read_alongside() -> None:
    assert RateLimitHeaders.parse({"Retry-After": "5"}, NOW).retry_after_seconds == 5.0
    assert not RateLimitHeaders.parse({"Retry-After": "5"}, NOW).is_empty


def test_now_defaults_to_the_current_time() -> None:
    assert RateLimitHeaders.parse({"retry-after": "7"}).retry_after_seconds == 7.0


@pytest.mark.parametrize(
    ("reset", "window"),
    [(0.0, QuotaWindow.MINUTE), (60.0, QuotaWindow.MINUTE), (61.0, QuotaWindow.DAY)],
)
def test_the_window_follows_the_reset_delay(reset: float, window: QuotaWindow) -> None:
    assert RateLimitWindow(QuotaDimension.TOKENS, 10, 0, reset).window is window


def test_exhausted_when_nothing_is_left() -> None:
    assert RateLimitWindow(QuotaDimension.REQUESTS, 10, 0, 5).exhausted
    assert not RateLimitWindow(QuotaDimension.REQUESTS, 10, 1, 5).exhausted


def test_more_left_than_the_limit_is_incoherent() -> None:
    parsed = RateLimitHeaders.parse({**DOCUMENTED, "x-ratelimit-remaining-requests": "999"}, NOW)
    assert parsed.requests is None
    assert parsed.tokens is not None


def test_a_zero_limit_denies_access() -> None:
    assert RateLimitWindow(QuotaDimension.TOKENS, 0, 0, 30).denies_access
    assert not RateLimitWindow(QuotaDimension.TOKENS, 1, 0, 30).denies_access
