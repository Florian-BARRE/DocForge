# ====== Code Summary ======
# HeaderDurations — reads the two time values a provider puts in its rate-limit answers: the reset
# duration of an ``x-ratelimit-reset-*`` header (``49s``, ``5h12m30s``, ``250ms``, ``6m0s``, or a bare
# number of seconds) and a ``Retry-After`` header (delay-seconds or an HTTP date, RFC 9110 §10.2.3).
# A value it cannot read is reported as ``None`` (treated by the callers as "header absent"), never
# guessed: a wrong reset would either hammer the provider or park a job for nothing. A delay that is
# not finite, or longer than its named maximum, is unreadable too: provider limits reset within a
# minute or a day, so a larger value is a misread (an epoch timestamp from another gateway, a garbage
# header) and would overflow a ``timedelta`` downstream.
# The embedder's own ``Retry-After`` reading (``nodes/embed/base/resilience.py``) predates this unit
# and is meant to move onto it when the quota primitives are wired.

# ====== Standard Library Imports ======
import math
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

# One ``<number><unit>`` component of a duration; ``ms`` must be tried before ``m``.
_COMPONENT = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_UNIT_SECONDS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
# Units must appear from the largest to the smallest, each at most once (``5h12m30s``, not ``30s5h``).
_UNIT_ORDER = ("h", "m", "s", "ms")

# The longest reset a per-minute or per-day limit can announce, with an hour of margin.
MAX_RESET_SECONDS = 25 * 3600.0
# The longest ``Retry-After`` honoured: a provider asking for more than a day is misread or broken.
MAX_RETRY_AFTER_SECONDS = 25 * 3600.0


class HeaderDurations:
    """Static parsers for the reset and retry delays carried by provider rate-limit headers."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("HeaderDurations is a static-only class and cannot be instantiated.")

    @staticmethod
    def reset_seconds(value: str | None) -> float | None:
        """
        Read an ``x-ratelimit-reset-*`` duration as seconds.

        Accepts the compound Go-style form providers send (``49s``, ``5h12m30s``, ``1m0.5s``,
        ``250ms``) and a bare non-negative number of seconds (``49``, ``0.5``).

        Args:
            value (str | None): The raw header value, or None when the header is absent.

        Returns:
            float | None: The delay in seconds, or None when absent, unreadable, not finite or
                beyond ``MAX_RESET_SECONDS``.
        """
        if value is None:
            return None
        text = value.strip().lower()
        if not text:
            return None
        if HeaderDurations._is_plain_number(text):
            return HeaderDurations._bounded(float(text), MAX_RESET_SECONDS)
        return HeaderDurations._bounded(HeaderDurations._compound_seconds(text), MAX_RESET_SECONDS)

    @staticmethod
    def retry_after_seconds(value: str | None, now: datetime) -> float | None:
        """
        Read a ``Retry-After`` header as a delay from ``now``.

        Args:
            value (str | None): The raw header value: delay-seconds or an HTTP date.
            now (datetime): The timezone-aware reference instant for an HTTP-date value.

        Returns:
            float | None: The delay in seconds (0 for a date already past), or None when absent,
                unreadable, not finite or beyond ``MAX_RETRY_AFTER_SECONDS``.

        Raises:
            ValueError: ``now`` is naive (a date difference would silently use the local zone).
        """
        if now.tzinfo is None:
            raise ValueError("retry_after_seconds needs a timezone-aware 'now'.")
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if HeaderDurations._is_plain_number(text):
            return HeaderDurations._bounded(float(text), MAX_RETRY_AFTER_SECONDS)
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:  # an HTTP date is GMT by definition (RFC 9110 §5.6.7)
            when = when.replace(tzinfo=UTC)
        return HeaderDurations._bounded(
            max(0.0, (when - now).total_seconds()), MAX_RETRY_AFTER_SECONDS
        )

    @staticmethod
    def _bounded(seconds: float | None, maximum: float) -> float | None:
        """``seconds`` when finite and within ``maximum``, else None (an unusable delay)."""
        if seconds is None or not math.isfinite(seconds) or seconds > maximum:
            return None
        return seconds

    @staticmethod
    def _is_plain_number(text: str) -> bool:
        """Whether ``text`` is a finite, non-negative decimal number with no unit."""
        if not text[0].isdigit():
            return False
        try:
            number = float(text)
        except ValueError:
            return False
        return math.isfinite(number)

    @staticmethod
    def _compound_seconds(text: str) -> float | None:
        """Sum the ``<number><unit>`` parts of ``text``; None unless they cover it exactly, in order."""
        position = 0
        total = 0.0
        last_rank = -1
        for match in _COMPONENT.finditer(text):
            if match.start() != position:
                return None
            rank = _UNIT_ORDER.index(match.group(2))
            if rank <= last_rank:
                return None
            last_rank = rank
            total += float(match.group(1)) * _UNIT_SECONDS[match.group(2)]
            position = match.end()
        if position == 0 or position != len(text):
            return None
        return total


__all__ = ["MAX_RESET_SECONDS", "MAX_RETRY_AFTER_SECONDS", "HeaderDurations"]
