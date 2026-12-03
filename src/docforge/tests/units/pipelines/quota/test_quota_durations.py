# ====== Code Summary ======
# HeaderDurations: the reset durations of ``x-ratelimit-reset-*`` (the documented ``49s`` and
# ``5h12m30s``, plus ``ms``, fractional and bare-seconds forms) and ``Retry-After`` (seconds or an HTTP
# date). Absent, malformed, out-of-order, negative, non-finite and oversized values (an epoch
# timestamp, more than a day) read as None, never as a guess.

# ====== Standard Library Imports ======
from datetime import UTC, datetime, timedelta

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    MAX_RESET_SECONDS,
    MAX_RETRY_AFTER_SECONDS,
    HeaderDurations,
)

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("49s", 49.0),
        ("5h12m30s", 5 * 3600 + 12 * 60 + 30.0),
        ("6m0s", 360.0),
        ("1m0.5s", 60.5),
        ("250ms", 0.25),
        ("1s500ms", 1.5),
        ("2h", 7200.0),
        (" 49S ", 49.0),
        ("49", 49.0),
        ("0.5", 0.5),
        ("0s", 0.0),
    ],
)
def test_reset_durations_are_read_as_seconds(value: str, seconds: float) -> None:
    assert HeaderDurations.reset_seconds(value) == pytest.approx(seconds)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "soon",
        "-5s",
        "-5",
        "30s5h",
        "5h5h",
        "5x",
        "s",
        "12m30",
        "1e999",
        "inf",
        "nan",
    ],
)
def test_unreadable_reset_durations_are_none(value: str | None) -> None:
    assert HeaderDurations.reset_seconds(value) is None


def test_retry_after_in_seconds() -> None:
    assert HeaderDurations.retry_after_seconds("5", NOW) == 5.0
    assert HeaderDurations.retry_after_seconds("600", NOW) == 600.0


def test_retry_after_as_an_http_date() -> None:
    assert HeaderDurations.retry_after_seconds("Wed, 02 Dec 2026 12:01:30 GMT", NOW) == 90.0


def test_retry_after_date_in_the_past_is_zero() -> None:
    past = (NOW - timedelta(minutes=5)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert HeaderDurations.retry_after_seconds(past, NOW) == 0.0


@pytest.mark.parametrize("value", [None, "", "later", "-3", "Wed, 99 Foo 2026"])
def test_unreadable_retry_after_is_none(value: str | None) -> None:
    assert HeaderDurations.retry_after_seconds(value, NOW) is None


def test_retry_after_refuses_a_naive_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        HeaderDurations.retry_after_seconds("5", datetime(2026, 12, 2, 12, 0, 0))


def test_the_class_is_static_only() -> None:
    with pytest.raises(TypeError):
        HeaderDurations()


@pytest.mark.parametrize(
    "value",
    [
        "9" * 400 + "s",  # a float overflow: inf
        "9" * 400,
        "1733150000",  # an epoch timestamp from another gateway, not a delay
        "26h",
        "25h0m1s",
    ],
)
def test_resets_beyond_a_day_are_unreadable(value: str) -> None:
    assert HeaderDurations.reset_seconds(value) is None


def test_the_reset_maximum_itself_is_read() -> None:
    assert MAX_RESET_SECONDS == 25 * 3600
    assert HeaderDurations.reset_seconds("25h") == MAX_RESET_SECONDS
    assert HeaderDurations.reset_seconds("23h59m59s") == 86_399


@pytest.mark.parametrize(
    "value", ["99999999999999", "9" * 400, "90001", "Fri, 01 Jan 2100 00:00:00 GMT"]
)
def test_retry_after_beyond_its_cap_is_unreadable(value: str) -> None:
    assert HeaderDurations.retry_after_seconds(value, NOW) is None


def test_retry_after_at_its_cap_is_read() -> None:
    assert HeaderDurations.retry_after_seconds("90000", NOW) == MAX_RETRY_AFTER_SECONDS
