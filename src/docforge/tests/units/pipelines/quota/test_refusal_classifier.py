# ====== Code Summary ======
# ProviderRefusalClassifier: every row of the refusal table. A 429 waits for the binding budget's reset
# (in place up to the inline budget, suspending beyond), a request larger than the per-minute token
# limit fails at once, a zero limit is permanent, a 503 with Retry-After is "provider busy", timeouts
# and 5xx are transient, any other 4xx is permanent, a billing code or type of the error body fails
# at once (BILLING, even on a 429), a success is not a refusal, no wait is shorter than
# MIN_WAIT_SECONDS, and an aberrant delay never reaches a verdict.

# ====== Standard Library Imports ======
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    BILLING_ERROR_CODES,
    BILLING_ERROR_TYPES,
    DEFAULT_MAX_INLINE_WAIT_SECONDS,
    MIN_WAIT_SECONDS,
    ProviderRefusalClassifier,
    QuotaDimension,
    QuotaWindow,
    RateLimitHeaders,
    RefusalClass,
    RefusalVerdict,
)

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
NO_HEADERS = RateLimitHeaders()


def _headers(**values: str) -> RateLimitHeaders:
    """Parse ``x-ratelimit-*`` headers given as ``limit_requests="60"`` keyword arguments."""
    names = {key.replace("_", "-"): value for key, value in values.items()}
    raw = {
        (name if name == "retry-after" else f"x-ratelimit-{name}"): value
        for name, value in names.items()
    }
    return RateLimitHeaders.parse(raw, NOW)


def _minute_requests_exhausted() -> RateLimitHeaders:
    return _headers(limit_requests="10", remaining_requests="0", reset_requests="49s")


def _day_tokens_exhausted() -> RateLimitHeaders:
    return _headers(
        limit_requests="50",
        remaining_requests="40",
        reset_requests="20s",
        limit_tokens="2460000",
        remaining_tokens="0",
        reset_tokens="5h12m30s",
    )


def test_429_on_the_minute_waits_in_place() -> None:
    verdict = ProviderRefusalClassifier().classify(429, _minute_requests_exhausted())
    assert verdict == RefusalVerdict(
        RefusalClass.QUOTA_SHORT,
        wait_seconds=49.0,
        dimension=QuotaDimension.REQUESTS,
        window=QuotaWindow.MINUTE,
        suspends=False,
    )


def test_429_on_the_day_suspends_until_the_reset() -> None:
    verdict = ProviderRefusalClassifier().classify(429, _day_tokens_exhausted())
    assert verdict.refusal_class is RefusalClass.QUOTA_LONG
    assert verdict.wait_seconds == 5 * 3600 + 12 * 60 + 30
    assert verdict.dimension is QuotaDimension.TOKENS
    assert verdict.window is QuotaWindow.DAY
    assert verdict.suspends


def test_the_inline_budget_is_the_boundary() -> None:
    at = _headers(limit_requests="5", remaining_requests="0", reset_requests="90s")
    past = _headers(limit_requests="5", remaining_requests="0", reset_requests="91s")
    classifier = ProviderRefusalClassifier()
    assert DEFAULT_MAX_INLINE_WAIT_SECONDS == 90.0
    assert classifier.classify(429, at).refusal_class is RefusalClass.QUOTA_SHORT
    assert classifier.classify(429, past).refusal_class is RefusalClass.QUOTA_LONG


def test_a_token_remainder_below_the_estimate_binds() -> None:
    # Requests are exhausted for 20 s, but tokens (day) cannot fit the 5 000-token prompt either:
    # retrying after 20 s would only be refused again, so the day reset binds.
    headers = _headers(
        limit_requests="50",
        remaining_requests="0",
        reset_requests="20s",
        limit_tokens="2460000",
        remaining_tokens="1000",
        reset_tokens="3h",
    )
    verdict = ProviderRefusalClassifier().classify(429, headers, estimate_tokens=5000)
    assert verdict.refusal_class is RefusalClass.QUOTA_LONG
    assert verdict.dimension is QuotaDimension.TOKENS
    assert verdict.wait_seconds == 3 * 3600


def test_without_an_exhausted_budget_the_token_window_binds() -> None:
    headers = _headers(
        limit_requests="50",
        remaining_requests="3",
        reset_requests="20s",
        limit_tokens="128000",
        remaining_tokens="900",
        reset_tokens="40s",
    )
    verdict = ProviderRefusalClassifier().classify(429, headers)
    assert verdict.wait_seconds == 40.0
    assert verdict.dimension is QuotaDimension.TOKENS
    assert verdict.refusal_class is RefusalClass.QUOTA_SHORT


def test_a_header_less_429_is_short_with_no_hint() -> None:
    assert ProviderRefusalClassifier().classify(429, NO_HEADERS) == RefusalVerdict(
        RefusalClass.QUOTA_SHORT
    )


def test_a_429_retry_after_longer_than_the_reset_wins() -> None:
    headers = _headers(
        limit_requests="10", remaining_requests="0", reset_requests="10s", retry_after="600"
    )
    verdict = ProviderRefusalClassifier().classify(429, headers)
    assert verdict.wait_seconds == 600.0
    assert verdict.refusal_class is RefusalClass.QUOTA_LONG


def test_a_429_with_only_retry_after() -> None:
    verdict = ProviderRefusalClassifier().classify(429, _headers(retry_after="30"))
    assert verdict == RefusalVerdict(RefusalClass.QUOTA_SHORT, wait_seconds=30.0)


def test_a_request_larger_than_the_minute_token_limit_never_waits() -> None:
    headers = _headers(limit_tokens="128000", remaining_tokens="128000", reset_tokens="30s")
    classifier = ProviderRefusalClassifier()
    verdict = classifier.classify(429, headers, estimate_tokens=130_000)
    assert verdict == RefusalVerdict(
        RefusalClass.REQUEST_TOO_LARGE,
        dimension=QuotaDimension.TOKENS,
        window=QuotaWindow.MINUTE,
    )
    assert not verdict.suspends
    assert verdict.wait_seconds is None


def test_the_size_check_also_runs_before_a_call() -> None:
    minute = _headers(limit_tokens="128000", remaining_tokens="5", reset_tokens="30s")
    classifier = ProviderRefusalClassifier()
    assert classifier.exceeds_minute_limit(128_001, minute)
    assert not classifier.exceeds_minute_limit(128_000, minute)
    assert not classifier.exceeds_minute_limit(None, minute)


def test_a_day_window_header_falls_back_to_the_declared_minute_limit() -> None:
    # The headers describe the day (the window with the least left): its limit says nothing about
    # the minute, so only the declared per-minute limit can tell a request is too large.
    day = _headers(limit_tokens="2460000", remaining_tokens="0", reset_tokens="5h")
    assert not ProviderRefusalClassifier().exceeds_minute_limit(200_000, day)
    declared = ProviderRefusalClassifier(minute_token_limit=128_000)
    assert declared.exceeds_minute_limit(200_000, day)
    assert declared.exceeds_minute_limit(200_000, NO_HEADERS)
    verdict = declared.classify(429, day, estimate_tokens=200_000)
    assert verdict.refusal_class is RefusalClass.REQUEST_TOO_LARGE


@pytest.mark.parametrize(("retry_after", "suspends"), [("5", False), ("600", True)])
def test_503_with_retry_after_is_provider_busy(retry_after: str, suspends: bool) -> None:
    verdict = ProviderRefusalClassifier().classify(503, _headers(retry_after=retry_after))
    assert verdict.refusal_class is RefusalClass.PROVIDER_BUSY
    assert verdict.wait_seconds == float(retry_after)
    assert verdict.suspends is suspends


@pytest.mark.parametrize("status", [None, 408, 500, 502, 503, 504, 599])
def test_timeouts_and_server_errors_are_transient(status: int | None) -> None:
    assert ProviderRefusalClassifier().classify(status, NO_HEADERS) == RefusalVerdict(
        RefusalClass.TRANSIENT
    )


def test_a_502_with_retry_after_is_still_transient() -> None:
    verdict = ProviderRefusalClassifier().classify(502, _headers(retry_after="5"))
    assert verdict.refusal_class is RefusalClass.TRANSIENT


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 422])
def test_other_client_errors_are_permanent(status: int) -> None:
    verdict = ProviderRefusalClassifier().classify(status, _minute_requests_exhausted())
    assert verdict == RefusalVerdict(RefusalClass.PERMANENT)


@pytest.mark.parametrize("status", [200, 204, 302])
def test_a_success_is_not_a_refusal(status: int) -> None:
    with pytest.raises(ValueError, match="not a provider refusal"):
        ProviderRefusalClassifier().classify(status, NO_HEADERS)


def test_a_custom_inline_budget() -> None:
    classifier = ProviderRefusalClassifier(max_inline_wait_seconds=10)
    verdict = classifier.classify(429, _minute_requests_exhausted())
    assert verdict.refusal_class is RefusalClass.QUOTA_LONG
    assert verdict.suspends


@pytest.mark.parametrize("kwargs", [{"max_inline_wait_seconds": -1}, {"minute_token_limit": 0}])
def test_invalid_policies_fail_at_construction(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        ProviderRefusalClassifier(**kwargs)


def test_a_prompt_refused_for_its_size_waits_for_the_token_window_not_the_day() -> None:
    # The provider counts the prompt with its own tokenizer (1 200 tokens) against the 1 100 left in
    # the minute, while our estimate says 1 000: nothing looks exhausted. The token window binds
    # (30 s), never the 5-hour request window that still has 400 calls left.
    headers = _headers(
        limit_requests="1000",
        remaining_requests="400",
        reset_requests="5h12m30s",
        limit_tokens="128000",
        remaining_tokens="1100",
        reset_tokens="30s",
    )
    for estimate in (1000, None):
        verdict = ProviderRefusalClassifier().classify(429, headers, estimate_tokens=estimate)
        assert verdict == RefusalVerdict(
            RefusalClass.QUOTA_SHORT,
            wait_seconds=30.0,
            dimension=QuotaDimension.TOKENS,
            window=QuotaWindow.MINUTE,
            suspends=False,
        )


def test_without_an_exhausted_budget_nor_tokens_the_request_window_binds() -> None:
    day = _headers(limit_requests="1000", remaining_requests="400", reset_requests="5h")
    verdict = ProviderRefusalClassifier().classify(429, day)
    assert verdict.dimension is QuotaDimension.REQUESTS
    assert verdict.wait_seconds == 5 * 3600


@pytest.mark.parametrize("dimension", ["requests", "tokens"])
def test_a_zero_limit_means_no_access_and_is_permanent(dimension: str) -> None:
    headers = _headers(
        **{f"limit_{dimension}": "0", f"remaining_{dimension}": "0", f"reset_{dimension}": "30s"}
    )
    classifier = ProviderRefusalClassifier()
    verdict = classifier.classify(429, headers, estimate_tokens=500)
    assert verdict.refusal_class is RefusalClass.PERMANENT
    assert verdict.wait_seconds is None
    assert not classifier.exceeds_minute_limit(500, headers)


def test_a_zero_second_reset_still_waits_the_floor() -> None:
    headers = _headers(limit_requests="10", remaining_requests="0", reset_requests="0s")
    verdict = ProviderRefusalClassifier().classify(429, headers)
    assert MIN_WAIT_SECONDS == 1.0
    assert verdict.wait_seconds == MIN_WAIT_SECONDS
    assert verdict.refusal_class is RefusalClass.QUOTA_SHORT


def test_a_zero_retry_after_on_503_still_waits_the_floor() -> None:
    verdict = ProviderRefusalClassifier().classify(503, _headers(retry_after="0"))
    assert verdict.wait_seconds == MIN_WAIT_SECONDS


@pytest.mark.parametrize(
    "reset",
    [
        "9" * 400 + "s",  # overflows to inf
        "1733150000",  # an epoch timestamp from another gateway, not a delay
    ],
)
def test_an_aberrant_reset_never_reaches_the_verdict(reset: str) -> None:
    headers = _headers(limit_requests="10", remaining_requests="0", reset_requests=reset)
    assert ProviderRefusalClassifier().classify(429, headers) == RefusalVerdict(
        RefusalClass.QUOTA_SHORT
    )


def test_an_aberrant_retry_after_never_reaches_the_verdict() -> None:
    headers = _headers(
        limit_requests="10",
        remaining_requests="0",
        reset_requests="49s",
        retry_after="99999999999999",
    )
    assert ProviderRefusalClassifier().classify(429, headers).wait_seconds == 49.0
    busy = ProviderRefusalClassifier().classify(503, _headers(retry_after="99999999999999"))
    assert busy == RefusalVerdict(RefusalClass.TRANSIENT)


# ---------------------- Billing codes and types of the error body ---------------------- #

# The codes OpenAI documents today for a billing 429 (error-codes guide and usage-limits article).
DOCUMENTED_BILLING_CODES = [
    "credit_balance_exhausted",
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
]
LEGACY_BILLING_CODES = ["insufficient_quota", "billing_hard_limit_reached"]


def test_billing_codes_are_the_documented_ones_plus_the_legacy_ones() -> None:
    assert BILLING_ERROR_CODES == {*DOCUMENTED_BILLING_CODES, *LEGACY_BILLING_CODES}
    assert BILLING_ERROR_TYPES == {"insufficient_quota"}


@pytest.mark.parametrize("code", DOCUMENTED_BILLING_CODES + LEGACY_BILLING_CODES)
def test_a_billing_code_on_a_429_fails_at_once_despite_a_quota_wait(code: str) -> None:
    # An account without credit answers 429 with rate-limit headers that look like a day wait:
    # without the body code it would park the job until the reset, for nothing.
    verdict = ProviderRefusalClassifier().classify(429, _day_tokens_exhausted(), error_code=code)
    assert verdict == RefusalVerdict(RefusalClass.BILLING)
    assert verdict.wait_seconds is None
    assert not verdict.suspends


def test_a_billing_type_alone_fails_at_once() -> None:
    verdict = ProviderRefusalClassifier().classify(
        429, _day_tokens_exhausted(), error_type="insufficient_quota"
    )
    assert verdict == RefusalVerdict(RefusalClass.BILLING)


def test_a_billing_type_wins_over_an_unknown_code() -> None:
    verdict = ProviderRefusalClassifier().classify(
        429, _day_tokens_exhausted(), error_code="something_new", error_type="insufficient_quota"
    )
    assert verdict.refusal_class is RefusalClass.BILLING


@pytest.mark.parametrize("status", [400, 402, 403, 429])
def test_a_billing_code_wins_on_any_4xx(status: int) -> None:
    verdict = ProviderRefusalClassifier().classify(
        status, NO_HEADERS, error_code="credit_balance_exhausted"
    )
    assert verdict.refusal_class is RefusalClass.BILLING


def test_a_billing_code_is_read_case_and_space_insensitively() -> None:
    verdict = ProviderRefusalClassifier().classify(
        429, _minute_requests_exhausted(), error_code="  Credit_Balance_Exhausted "
    )
    assert verdict.refusal_class is RefusalClass.BILLING


@pytest.mark.parametrize(
    ("code", "error_type"),
    [
        (None, None),
        ("", ""),
        ("rate_limit_exceeded", "requests"),
        ("slow_down", "rate_limit_error"),
        ("insufficient_quota_x", None),
        (None, "credit_balance_exhausted"),  # a code value in the type field is not a billing type
    ],
)
def test_another_code_or_type_keeps_the_quota_wait(
    code: str | None, error_type: str | None
) -> None:
    verdict = ProviderRefusalClassifier().classify(
        429, _minute_requests_exhausted(), error_code=code, error_type=error_type
    )
    assert verdict.refusal_class is RefusalClass.QUOTA_SHORT
    assert verdict.wait_seconds == 49.0


@pytest.mark.parametrize("value", [429, 402, 4.29, True, ["insufficient_quota"], {"x": 1}])
def test_a_code_or_type_that_is_not_a_string_counts_as_absent(value: object) -> None:
    # Some compatible providers put the HTTP status in error.code: the body is untrusted.
    classifier = ProviderRefusalClassifier()
    for verdict in (
        classifier.classify(429, _minute_requests_exhausted(), error_code=value),
        classifier.classify(429, _minute_requests_exhausted(), error_type=value),
    ):
        assert verdict.refusal_class is RefusalClass.QUOTA_SHORT
        assert verdict.wait_seconds == 49.0


@pytest.mark.parametrize("status", [None, 500, 503])
def test_a_billing_code_does_not_change_a_transient_failure(status: int | None) -> None:
    verdict = ProviderRefusalClassifier().classify(
        status, NO_HEADERS, error_code="credit_balance_exhausted", error_type="insufficient_quota"
    )
    assert verdict.refusal_class is RefusalClass.TRANSIENT
