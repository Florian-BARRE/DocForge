# ====== Code Summary ======
# RateLimitHeaders — the parsed state of a provider's quota as its response headers describe it, on a
# success as well as on a refusal. Two independent dimensions (``x-ratelimit-{limit,remaining,reset}-
# requests`` and ``...-tokens``), each possibly over a different window: when a provider has both a
# per-minute and a per-day limit, the headers describe the one with the least left, so ``requests``
# can describe the minute while ``tokens`` describes the day. A dimension whose headers are absent
# has no limit (``None``); a malformed or incoherent value (``remaining`` above ``limit``) makes its
# dimension unknown (``None``) rather than a guess. ``Retry-After`` (seconds or an HTTP date) is read alongside. Pure: no clock is read unless
# the caller omits ``now``.

# ====== Standard Library Imports ======
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

# ====== Internal Project Imports ======
from .durations import HeaderDurations
from .enums import QuotaDimension, QuotaWindow

_HEADER_PREFIX = "x-ratelimit-"
# A reset at most this far away can only belong to a per-minute window.
_MINUTE_WINDOW_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class RateLimitWindow:
    """
    The state of one quota dimension, as the provider reported it.

    Attributes:
        dimension (QuotaDimension): What the limit counts (requests or tokens).
        limit (int): The limit of the window the headers describe.
        remaining (int): What is left in that window.
        reset_seconds (float): Delay until that window resets.
    """

    dimension: QuotaDimension
    limit: int
    remaining: int
    reset_seconds: float

    @property
    def window(self) -> QuotaWindow:
        """The window this state belongs to, inferred from its reset delay (a minute at most → MINUTE)."""
        return (
            QuotaWindow.MINUTE if self.reset_seconds <= _MINUTE_WINDOW_SECONDS else QuotaWindow.DAY
        )

    @property
    def denies_access(self) -> bool:
        """Whether the limit is zero: the account has no access to the model at all."""
        return self.limit == 0

    @property
    def exhausted(self) -> bool:
        """Whether nothing is left in the window."""
        return self.remaining <= 0


@dataclass(frozen=True, slots=True)
class RateLimitHeaders:
    """
    The quota state carried by one provider response.

    Attributes:
        requests (RateLimitWindow | None): The request budget, None when unlimited or unreadable.
        tokens (RateLimitWindow | None): The token budget, None when unlimited or unreadable.
        retry_after_seconds (float | None): The ``Retry-After`` delay, None when absent or unreadable.
    """

    requests: RateLimitWindow | None = None
    tokens: RateLimitWindow | None = None
    retry_after_seconds: float | None = None

    @classmethod
    def parse(cls, headers: Mapping[str, str], now: datetime | None = None) -> "RateLimitHeaders":
        """
        Read the rate-limit headers of one response.

        Args:
            headers (Mapping[str, str]): The response headers; names are matched case-insensitively,
                so a plain ``dict`` works as well as ``httpx.Headers``.
            now (datetime | None): Timezone-aware reference instant for an HTTP-date ``Retry-After``;
                None → the current UTC time.

        Returns:
            RateLimitHeaders: The parsed state (every field None when the provider sent nothing).
        """
        lowered = {name.lower(): value for name, value in headers.items()}
        return cls(
            requests=cls._window(lowered, QuotaDimension.REQUESTS),
            tokens=cls._window(lowered, QuotaDimension.TOKENS),
            retry_after_seconds=HeaderDurations.retry_after_seconds(
                lowered.get("retry-after"), now or datetime.now(UTC)
            ),
        )

    def window_of(self, dimension: QuotaDimension) -> RateLimitWindow | None:
        """The state of ``dimension``, None when the provider reported none."""
        return self.requests if dimension is QuotaDimension.REQUESTS else self.tokens

    @property
    def windows(self) -> tuple[RateLimitWindow, ...]:
        """The dimensions the provider reported, requests first."""
        return tuple(window for window in (self.requests, self.tokens) if window is not None)

    @property
    def is_empty(self) -> bool:
        """Whether the response carried no quota information at all."""
        return not self.windows and self.retry_after_seconds is None

    @staticmethod
    def _window(headers: Mapping[str, str], dimension: QuotaDimension) -> RateLimitWindow | None:
        """One dimension's state, None unless its three headers are all present and readable."""
        limit = RateLimitHeaders._count(headers.get(f"{_HEADER_PREFIX}limit-{dimension}"))
        remaining = RateLimitHeaders._count(headers.get(f"{_HEADER_PREFIX}remaining-{dimension}"))
        reset = HeaderDurations.reset_seconds(headers.get(f"{_HEADER_PREFIX}reset-{dimension}"))
        if limit is None or remaining is None or reset is None or remaining > limit:
            return None
        return RateLimitWindow(
            dimension=dimension, limit=limit, remaining=remaining, reset_seconds=reset
        )

    @staticmethod
    def _count(value: str | None) -> int | None:
        """A non-negative integer header value, None when absent or not one."""
        if value is None:
            return None
        text = value.strip()
        return int(text) if text.isdigit() and text.isascii() else None


__all__ = ["RateLimitHeaders", "RateLimitWindow"]
