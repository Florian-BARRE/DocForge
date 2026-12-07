# ====== Code Summary ======
# ScheduleWindowGate — a QuotaGate decorator that admits a call only inside its node's allowed hours.
# Outside them the call is deferred to the window's next opening with the reason SCHEDULE_WINDOW (the
# run parks until then); inside them the decision is the wrapped gate's (the shared quota budget). A
# node without allowed hours gets the wrapped gate unchanged. Settling (observe, release) always goes
# to the wrapped gate: a deferred call holds nothing, so only granted calls reach it. Pure apart from
# the injected clock.

# ====== Standard Library Imports ======
from collections.abc import Callable
from datetime import UTC, datetime

# ====== Local Project Imports ======
from .allowed_hours import AllowedHours
from .enums import QuotaWaitReason
from .gate import QuotaAdmission, QuotaGate
from .key import QuotaKey
from .rate_limit_headers import RateLimitHeaders
from .usage import QuotaUsage


class ScheduleWindowGate(QuotaGate):
    """Defers every call outside the allowed hours; delegates the rest to the wrapped gate."""

    def __init__(
        self,
        inner: QuotaGate,
        hours: AllowedHours,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """
        Args:
            inner (QuotaGate): The gate that decides inside the window (the shared budget).
            hours (AllowedHours): The node's allowed hours.
            clock (Callable[[], datetime] | None): Current timezone-aware instant; None → UTC now.
        """
        self._inner = inner
        self._hours = hours
        self._clock = clock or (lambda: datetime.now(UTC))

    @classmethod
    def wrap(
        cls,
        inner: QuotaGate,
        hours: AllowedHours | None,
        clock: Callable[[], datetime] | None = None,
    ) -> QuotaGate:
        """
        The gate a node uses: ``inner`` itself when it has no allowed hours, else ``inner`` windowed.

        Args:
            inner (QuotaGate): The process-wide gate (``QuotaGateRegistry.current()``).
            hours (AllowedHours | None): The node's allowed hours; None = always open.
            clock (Callable[[], datetime] | None): The caller's clock, so the window and the call
                read the same instant; None → UTC now.

        Returns:
            QuotaGate: The gate to admit the node's calls with.
        """
        return inner if hours is None else cls(inner, hours, clock)

    async def admit(
        self, key: QuotaKey, estimate_tokens: int, *, hold_seconds: float | None = None
    ) -> QuotaAdmission:
        """Defer to the next opening outside the window; ask the wrapped gate inside it."""
        now = self._clock()
        if not self._hours.is_open(now):
            return QuotaAdmission.deferred(
                key,
                estimate_tokens,
                self._hours.next_opening(now),
                reason=QuotaWaitReason.SCHEDULE_WINDOW,
            )
        return await self._inner.admit(key, estimate_tokens, hold_seconds=hold_seconds)

    async def observe(
        self,
        admission: QuotaAdmission,
        headers: RateLimitHeaders,
        usage: QuotaUsage | None,
    ) -> None:
        """Settle through the wrapped gate (only it granted the call)."""
        await self._inner.observe(admission, headers, usage)

    async def release(self, admission: QuotaAdmission) -> None:
        """Release through the wrapped gate (only it granted the call)."""
        await self._inner.release(admission)


__all__ = ["ScheduleWindowGate"]
