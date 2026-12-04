# ====== Code Summary ======
# AllowedHours — the daily time window a node may call its provider in (e.g. 22:00 to 04:00, Paris
# time), for an account whose quota is meant to be spent at night. Configured per node inside its
# quota policy, so per collection. The window is read on the wall clock of its IANA timezone: it may
# cross midnight (start after end), it follows daylight-saving changes, and an empty window (start
# equal to end) is refused, since "no allowed_hours" already means "always open". ``next_opening``
# gives the instant a closed window opens again, which becomes the resume time of a waiting job.
# Pure: no clock is read, the caller passes the instant.

# ====== Standard Library Imports ======
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# The timezone of a window that names none.
DEFAULT_TIMEZONE = "Europe/Paris"
# Days looked ahead for the next opening: today, tomorrow, and one spare for a skipped local time.
_LOOKAHEAD_DAYS = 3


class AllowedHours(BaseModel):
    """
    A daily window, on a timezone's wall clock, during which provider calls may go out.

    Attributes:
        start (time): Local time the window opens (inclusive).
        end (time): Local time the window closes (exclusive); before ``start`` = crosses midnight.
        timezone (str): IANA timezone the times are read in (``Europe/Paris`` by default).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    start: time = Field(description="Local time the window opens, e.g. 22:00 (inclusive).")
    end: time = Field(
        description="Local time the window closes, e.g. 04:00 (exclusive); before start = the "
        "window crosses midnight."
    )
    timezone: str = Field(
        default=DEFAULT_TIMEZONE, description="IANA timezone the times are read in."
    )

    # ───── Validation ─────

    @field_validator("start", "end")
    @classmethod
    def _naive_time(cls, value: time) -> time:
        """A wall-clock time: its zone is ``timezone``, never an offset of its own."""
        if value.tzinfo is not None:
            raise ValueError("allowed_hours times carry no offset; set 'timezone' instead.")
        return value

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        """An IANA name this system knows (fail at configuration time, not at the first call)."""
        name = value.strip()
        try:
            ZoneInfo(name)
        # A directory of the zone database (``Europe``) raises an OSError, not ZoneInfoNotFoundError.
        except (ZoneInfoNotFoundError, ValueError, OSError) as error:
            raise ValueError(
                f"Unknown timezone {name!r} (an IANA name such as 'Europe/Paris')."
            ) from error
        return name

    @model_validator(mode="after")
    def _not_empty(self) -> "AllowedHours":
        """An empty window would never open: refuse it rather than park every call for ever."""
        if self.start == self.end:
            raise ValueError(
                "allowed_hours start and end are equal: the window would be empty. "
                "Leave allowed_hours unset for a node that may call at any time."
            )
        return self

    # ───── Queries ─────

    @property
    def crosses_midnight(self) -> bool:
        """Whether the window opens one day and closes the next (e.g. 22:00 to 04:00)."""
        return self.end < self.start

    def is_open(self, at: datetime) -> bool:
        """
        Whether a call may go out at ``at``.

        Args:
            at (datetime): The instant (timezone-aware).

        Returns:
            bool: True inside the window, read on the timezone's wall clock.
        """
        local = self.__local(at).time()
        if self.crosses_midnight:
            return local >= self.start or local < self.end
        return self.start <= local < self.end

    def next_opening(self, at: datetime) -> datetime:
        """
        The instant the window next opens, ``at`` itself when it is open now.

        A start time the clock skips on a daylight-saving night (02:30 on the spring change) opens at
        the same elapsed instant after the change (03:30); a start the clock repeats opens at its
        first occurrence.

        Args:
            at (datetime): The instant (timezone-aware).

        Returns:
            datetime: The opening instant, in UTC, never before ``at``.
        """
        if self.is_open(at):
            return at.astimezone(UTC)
        zone = ZoneInfo(self.timezone)
        today = self.__local(at).date()
        reference = at.astimezone(UTC)
        for offset in range(_LOOKAHEAD_DAYS):
            day = today + timedelta(days=offset)
            opening = datetime.combine(day, self.start, tzinfo=zone).astimezone(UTC)
            if opening > reference:
                return opening
        # Unreachable for a non-empty window: tomorrow's opening is always ahead of ``at``.
        raise RuntimeError("No opening of the allowed hours found within the lookahead.")

    def __local(self, at: datetime) -> datetime:
        """``at`` on the window's wall clock; a naive instant is refused (its zone is unknown)."""
        if at.tzinfo is None:
            raise ValueError("AllowedHours needs a timezone-aware instant.")
        return at.astimezone(ZoneInfo(self.timezone))


__all__ = ["DEFAULT_TIMEZONE", "AllowedHours"]
