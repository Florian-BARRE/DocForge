# ====== Code Summary ======
# AllowedHours: the daily window read on its timezone's wall clock — a window across midnight, a
# daytime window, the next opening (today, tomorrow, never before the instant), daylight-saving nights
# (a start the clock skips or repeats, a window spanning the change), and the refusals at configuration
# time: an unknown, path-like or directory timezone, an empty window, a time with its own offset, a naive instant.

# ====== Standard Library Imports ======
from datetime import UTC, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

# ====== Third-Party Library Imports ======
import pytest
from pydantic import ValidationError

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import DEFAULT_TIMEZONE, AllowedHours

PARIS = ZoneInfo("Europe/Paris")
NIGHT = AllowedHours(start=time(22, 0), end=time(4, 0))
DAY = AllowedHours(start=time(9, 0), end=time(17, 30), timezone="Europe/Paris")


def _paris(*args: int) -> datetime:
    """A Paris wall-clock instant."""
    return datetime(*args, tzinfo=PARIS)


# ───── Configuration ─────


def test_defaults_to_paris_and_parses_blob_strings() -> None:
    hours = AllowedHours.model_validate({"start": "22:00", "end": "04:00"})
    assert hours.timezone == DEFAULT_TIMEZONE == "Europe/Paris"
    assert hours.crosses_midnight
    assert not DAY.crosses_midnight


@pytest.mark.parametrize(
    "name", ["Mars/Olympus", "", "../../etc/passwd", "/etc/localtime", "Europe", "America"]
)
def test_unknown_timezone_is_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="Unknown timezone"):
        AllowedHours(start=time(22), end=time(4), timezone=name)


def test_empty_window_is_refused() -> None:
    with pytest.raises(ValidationError, match="empty"):
        AllowedHours(start=time(22), end=time(22))


def test_time_with_its_own_offset_is_refused() -> None:
    with pytest.raises(ValidationError, match="offset"):
        AllowedHours(start=time(22, tzinfo=UTC), end=time(4))


def test_unknown_field_is_refused() -> None:
    with pytest.raises(ValidationError):
        AllowedHours.model_validate({"start": "22:00", "end": "04:00", "days": "mon-fri"})


def test_naive_instant_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        NIGHT.is_open(datetime(2026, 12, 4, 23, 0))


# ───── Window across midnight ─────


@pytest.mark.parametrize(
    ("at", "is_open"),
    [
        (_paris(2026, 12, 4, 21, 59), False),
        (_paris(2026, 12, 4, 22, 0), True),  # start is inclusive
        (_paris(2026, 12, 4, 23, 30), True),
        (_paris(2026, 12, 5, 0, 0), True),
        (_paris(2026, 12, 5, 3, 59), True),
        (_paris(2026, 12, 5, 4, 0), False),  # end is exclusive
        (_paris(2026, 12, 5, 12, 0), False),
    ],
)
def test_night_window_crosses_midnight(at: datetime, is_open: bool) -> None:
    assert NIGHT.is_open(at) is is_open


def test_window_is_read_on_its_own_wall_clock_whatever_the_instant_zone() -> None:
    # 21:30 UTC in December is 22:30 in Paris: open; 03:30 UTC is 04:30 in Paris: closed.
    assert NIGHT.is_open(datetime(2026, 12, 4, 21, 30, tzinfo=UTC))
    assert not NIGHT.is_open(datetime(2026, 12, 5, 3, 30, tzinfo=UTC))
    assert NIGHT.is_open(datetime(2026, 12, 4, 17, 30, tzinfo=timezone(timedelta(hours=-5))))


def test_next_opening_of_a_closed_night_window_is_tonight() -> None:
    opening = NIGHT.next_opening(_paris(2026, 12, 4, 10, 0))
    assert opening == _paris(2026, 12, 4, 22, 0)
    assert opening.tzinfo is UTC


def test_next_opening_of_an_open_window_is_now() -> None:
    now = _paris(2026, 12, 5, 1, 0)
    assert NIGHT.next_opening(now) == now


# ───── Daytime window ─────


def test_next_opening_after_a_daytime_window_closed_is_tomorrow() -> None:
    assert DAY.next_opening(_paris(2026, 12, 4, 18, 0)) == _paris(2026, 12, 5, 9, 0)
    assert DAY.next_opening(_paris(2026, 12, 4, 7, 0)) == _paris(2026, 12, 4, 9, 0)
    assert not DAY.is_open(_paris(2026, 12, 4, 17, 30))


# ───── Daylight-saving changes (Paris: 29/03/2026 02:00 → 03:00, 25/10/2026 03:00 → 02:00) ─────


def test_night_window_spans_the_spring_change() -> None:
    # The night of 28 to 29 March is an hour shorter, the window still closes at 04:00 local.
    assert NIGHT.is_open(_paris(2026, 3, 29, 3, 30))
    assert not NIGHT.is_open(_paris(2026, 3, 29, 4, 0))
    assert NIGHT.next_opening(_paris(2026, 3, 29, 12, 0)) == _paris(2026, 3, 29, 22, 0)
    assert NIGHT.next_opening(_paris(2026, 3, 29, 12, 0)) == datetime(
        2026, 3, 29, 20, 0, tzinfo=UTC
    )


def test_night_window_spans_the_autumn_change() -> None:
    assert NIGHT.next_opening(_paris(2026, 10, 24, 12, 0)) == datetime(
        2026, 10, 24, 20, 0, tzinfo=UTC
    )
    assert NIGHT.next_opening(_paris(2026, 10, 25, 12, 0)) == datetime(
        2026, 10, 25, 21, 0, tzinfo=UTC
    )
    # 02:30 happens twice on 25 October: both are inside the window.
    assert NIGHT.is_open(datetime(2026, 10, 25, 0, 30, tzinfo=UTC))
    assert NIGHT.is_open(datetime(2026, 10, 25, 1, 30, tzinfo=UTC))


def test_a_start_the_clock_skips_opens_at_the_same_elapsed_instant() -> None:
    hours = AllowedHours(start=time(2, 30), end=time(5, 0))
    opening = hours.next_opening(datetime(2026, 3, 28, 23, 0, tzinfo=UTC))  # 00:00 Paris
    # 02:30 does not exist on 29 March: the window opens at 01:30 UTC (03:30 summer time), open then.
    assert opening == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    assert hours.is_open(opening)


def test_a_start_the_clock_repeats_opens_at_its_first_occurrence() -> None:
    hours = AllowedHours(start=time(2, 30), end=time(5, 0))
    opening = hours.next_opening(datetime(2026, 10, 24, 22, 0, tzinfo=UTC))  # 00:00 Paris
    assert opening == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 summer time


def test_a_window_the_clock_skips_entirely_never_opens_in_the_past() -> None:
    hours = AllowedHours(start=time(2, 0), end=time(2, 30))
    now = datetime(2026, 3, 29, 0, 0, tzinfo=UTC)  # 01:00 Paris, the night 02:00-03:00 is skipped
    opening = hours.next_opening(now)
    assert opening > now
    # Asked again at that instant, the next opening moves forward (no wait loop on one instant).
    assert hours.next_opening(opening) > opening
