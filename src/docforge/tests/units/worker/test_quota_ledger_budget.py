# ====== Code Summary ======
# The shared quota ledger's decision rules, pure: an unknown or reset budget never blocks; a call is
# deferred to the reset when what is left minus what is in flight cannot cover it (requests count 1,
# tokens their estimate), to a short retry when only calls in flight stand in the way, to the latest
# reset when both budgets block; a call above the per-minute token limit is too large; a zero limit
# (no access) is left to the provider to refuse. Merging observations: the lowest remaining wins inside
# one window, a new window replaces the stored one.

# ====== Standard Library Imports ======
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
from quota_ledger.budget import DimensionState, QuotaBudget

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    AdmissionOutcome,
    QuotaDimension,
    QuotaKey,
    QuotaWaitReason,
    QuotaWindow,
    RateLimitWindow,
)

KEY = QuotaKey.for_account("https://api.example.test/v1", "sk-fake", "model-a")
NOW = 1_000_000.0
REQ = QuotaDimension.REQUESTS
TOK = QuotaDimension.TOKENS


def _state(dimension, remaining, *, limit=50, reset_in=40.0, window=QuotaWindow.MINUTE):
    return DimensionState(
        dimension=dimension,
        limit=limit,
        remaining=remaining,
        reset_at=NOW + reset_in,
        window=window,
    )


def _decide(*states, held_requests=0, held_tokens=0, estimate=100):
    budget = QuotaBudget(
        states=states,
        held_requests=held_requests,
        held_tokens=held_tokens,
        now=NOW,
        contention_retry_seconds=5.0,
    )
    return budget.decide(KEY, estimate, "r-1")


def _at(offset: float) -> datetime:
    return datetime.fromtimestamp(NOW + offset, UTC)


# ───── Admission ─────


def test_nothing_known_grants_with_the_reservation() -> None:
    admission = _decide()
    assert admission.admitted and admission.reservation_id == "r-1"


def test_room_left_grants() -> None:
    assert _decide(_state(REQ, 3), _state(TOK, 1000, limit=128_000)).admitted


def test_exhausted_requests_defer_to_the_reset() -> None:
    admission = _decide(_state(REQ, 0, reset_in=30.0))
    assert admission.outcome is AdmissionOutcome.DEFERRED
    assert admission.reason is QuotaWaitReason.PROVIDER_QUOTA
    assert admission.resume_at == _at(30.0)
    assert (admission.dimension, admission.window) == (REQ, QuotaWindow.MINUTE)


def test_a_day_window_defers_for_hours() -> None:
    admission = _decide(_state(REQ, 0, limit=1000, reset_in=5 * 3600.0, window=QuotaWindow.DAY))
    assert admission.resume_at == _at(5 * 3600.0)
    assert admission.window is QuotaWindow.DAY


def test_tokens_left_below_the_estimate_defer() -> None:
    admission = _decide(_state(TOK, 50, limit=2_460_000, reset_in=7200.0, window=QuotaWindow.DAY))
    assert admission.outcome is AdmissionOutcome.DEFERRED
    assert admission.dimension is TOK


def test_a_reset_that_passed_never_blocks() -> None:
    assert _decide(_state(REQ, 0, reset_in=-1.0)).admitted


def test_calls_in_flight_count_against_what_is_left() -> None:
    # 2 requests left, 2 in flight: the third waits — only for the in-flight calls to settle.
    admission = _decide(_state(REQ, 2, reset_in=40.0), held_requests=2)
    assert admission.outcome is AdmissionOutcome.DEFERRED
    assert admission.resume_at == _at(5.0)
    # Tokens in flight count by their estimates.
    assert not _decide(_state(TOK, 1000, limit=128_000), held_tokens=950).admitted
    assert _decide(_state(TOK, 1000, limit=128_000), held_tokens=900).admitted


def test_contention_never_waits_past_the_reset() -> None:
    admission = _decide(_state(REQ, 1, reset_in=2.0), held_requests=1)
    assert admission.resume_at == _at(2.0)


def test_the_latest_blocking_reset_wins() -> None:
    admission = _decide(
        _state(REQ, 0, reset_in=30.0),
        _state(TOK, 0, limit=2_460_000, reset_in=3600.0, window=QuotaWindow.DAY),
    )
    assert admission.resume_at == _at(3600.0)
    assert admission.dimension is TOK


def test_above_the_per_minute_token_limit_is_too_large() -> None:
    admission = _decide(_state(TOK, 128_000, limit=128_000), estimate=200_000)
    assert admission.outcome is AdmissionOutcome.TOO_LARGE
    assert admission.limit == 128_000


def test_a_day_token_limit_never_makes_a_call_too_large() -> None:
    state = _state(TOK, 100, limit=1000, reset_in=3600.0, window=QuotaWindow.DAY)
    assert _decide(state, estimate=5000).outcome is AdmissionOutcome.DEFERRED


def test_a_zero_limit_is_left_to_the_provider() -> None:
    assert _decide(_state(REQ, 0, limit=0), _state(TOK, 0, limit=0), estimate=10).admitted


# ───── Merging observations ─────


def _observed(remaining: int, reset: float, *, limit: int = 50) -> DimensionState:
    window = RateLimitWindow(dimension=REQ, limit=limit, remaining=remaining, reset_seconds=reset)
    return DimensionState.observed(window, NOW)


def test_first_observation_is_stored_on_the_server_clock() -> None:
    state = _observed(10, 30.0).merged(None, NOW)
    assert (state.remaining, state.reset_at, state.window) == (10, NOW + 30.0, QuotaWindow.MINUTE)


def test_an_older_answer_inside_the_same_window_never_gives_budget_back() -> None:
    stored = _observed(3, 30.0)
    late = _observed(7, 31.0)
    merged = late.merged(stored, NOW)
    assert merged.remaining == 3
    assert merged.reset_at == NOW + 31.0


def test_a_new_window_replaces_the_stored_one() -> None:
    stored = _observed(0, 5.0)
    fresh = _observed(49, 59.0)
    assert fresh.merged(stored, NOW).remaining == 49


def test_a_stale_stored_state_is_replaced() -> None:
    stored = _observed(0, 30.0)
    later = NOW + 60.0
    fresh = DimensionState.observed(
        RateLimitWindow(dimension=REQ, limit=50, remaining=40, reset_seconds=30.0), later
    )
    assert fresh.merged(stored, later).remaining == 40


def test_a_switch_between_minute_and_day_replaces_the_state() -> None:
    stored = _observed(5, 30.0)
    day = DimensionState.observed(
        RateLimitWindow(dimension=REQ, limit=1000, remaining=2, reset_seconds=31.0 + 3600), NOW
    )
    assert day.merged(stored, NOW).window is QuotaWindow.DAY
