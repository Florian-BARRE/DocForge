# ====== Code Summary ======
# HeaderDurations — reads the two time values a provider puts in its rate-limit answers: the reset
# duration of an ``x-ratelimit-reset-*`` header (``49s``, ``5h12m30s``, ``250ms``, ``6m0s``, or a bare
# number of seconds) and a ``Retry-After`` header (delay-seconds or an HTTP date, RFC 9110 §10.2.3).
# A value it cannot read is reported as ``None`` (treated by the callers as "header absent"), never
# guessed: a wrong reset would either hammer the provider or park a job for nothing.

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
            float | None: The delay in seconds, or None when absent or unreadable.
        """
        if value is None:
            return None
        text = value.strip().lower()
        if not text:
            return None
        if HeaderDurations._is_plain_number(text):
            return float(text)
        return HeaderDurations._compound_seconds(text)

    @staticmethod
    def retry_after_seconds(value: str | None, now: datetime) -> float | None:
        """
        Read a ``Retry-After`` header as a delay from ``now``.

        Args:
            value (str | None): The raw header value: delay-seconds or an HTTP date.
            now (datetime): The timezone-aware reference instant for an HTTP-date value.

        Returns:
            float | None: The delay in seconds (0 for a date already past), or None when absent or
                unreadable.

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
            return float(text)
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:  # an HTTP date is GMT by definition (RFC 9110 §5.6.7)
            when = when.replace(tzinfo=UTC)
        return max(0.0, (when - now).total_seconds())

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


__all__ = ["HeaderDurations"]
