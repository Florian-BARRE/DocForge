# ====== Code Summary ======
# QuotaGate — the pure-engine seam through which a provider call asks "may this request go out now
# against this account's quota?" and reports what the provider then said. Modelled on ProviderLimiter:
# the engine ships only the contract, the no-op default and the process-wide registry; a shared
# implementation (a budget all worker processes see) lives at the edge and is installed at startup.
# Unbound (unit tests, a deployment without quota support) resolves to the no-op, which admits every
# call and records nothing, so behaviour is unchanged. One call follows ``admit`` → the request →
# exactly one of ``observe`` (the provider answered, success or refusal) or ``release`` (no answer).
# Only a granted call is settled; a deferred call waits, a too-large call fails without being sent.
# The caller says how long its call may stay in flight (``hold_seconds``): a granted call's budget is
# held at least that long, so a reservation never expires while its call is still out.
# A deferred call says why it waits (QuotaWaitReason): the exhausted quota or a closed time window.

# ====== Standard Library Imports ======
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

# ====== Internal Project Imports ======
from .enums import AdmissionOutcome, QuotaDimension, QuotaWaitReason, QuotaWindow
from .key import QuotaKey
from .rate_limit_headers import RateLimitHeaders
from .usage import QuotaUsage


@dataclass(frozen=True, slots=True)
class QuotaAdmission:
    """
    The gate's answer to one call: go now, not before ``resume_at``, or never (too large).

    Attributes:
        key (QuotaKey): The quota the call is counted against.
        estimate_tokens (int): The token estimate the call was admitted (or refused) with.
        outcome (AdmissionOutcome): Granted, deferred or too large.
        reservation_id (str | None): The gate's handle on the budget held for a granted call.
        resume_at (datetime | None): When a deferred call may be tried again (timezone-aware).
        dimension (QuotaDimension | None): The budget that refused the call, when known.
        window (QuotaWindow | None): The window of that budget, when known.
        limit (int | None): For a too-large call, the per-minute token limit it exceeds.
        reason (QuotaWaitReason | None): Why a deferred call waits; None for any other outcome.
    """

    key: QuotaKey
    estimate_tokens: int
    outcome: AdmissionOutcome
    reservation_id: str | None = None
    resume_at: datetime | None = None
    dimension: QuotaDimension | None = None
    window: QuotaWindow | None = None
    limit: int | None = None
    reason: QuotaWaitReason | None = None

    def __post_init__(self) -> None:
        """Each outcome carries exactly the fields that make sense for it."""
        if self.estimate_tokens < 0:
            raise ValueError("estimate_tokens must be >= 0.")
        if self.outcome is not AdmissionOutcome.DEFERRED and self.resume_at is not None:
            raise ValueError(f"A {self.outcome} call has no resume_at.")
        if self.outcome is not AdmissionOutcome.GRANTED and self.reservation_id is not None:
            raise ValueError(f"A {self.outcome} call holds no reservation.")
        if self.outcome is AdmissionOutcome.DEFERRED and (
            self.resume_at is None or self.resume_at.tzinfo is None
        ):
            raise ValueError("A deferred call needs a timezone-aware resume_at.")
        if self.outcome is AdmissionOutcome.TOO_LARGE and (
            self.limit is None or self.estimate_tokens <= self.limit
        ):
            raise ValueError("A too-large call needs the limit its estimate exceeds.")
        if self.outcome is not AdmissionOutcome.TOO_LARGE and self.limit is not None:
            raise ValueError("Only a too-large call carries a limit.")
        if (self.outcome is AdmissionOutcome.DEFERRED) != (self.reason is not None):
            raise ValueError("A deferred call, and only a deferred call, carries a wait reason.")

    @property
    def admitted(self) -> bool:
        """Whether the call may go out now."""
        return self.outcome is AdmissionOutcome.GRANTED

    @classmethod
    def granted(
        cls, key: QuotaKey, estimate_tokens: int, reservation_id: str | None = None
    ) -> "QuotaAdmission":
        """The call may go out now."""
        return cls(
            key=key,
            estimate_tokens=estimate_tokens,
            outcome=AdmissionOutcome.GRANTED,
            reservation_id=reservation_id,
        )

    @classmethod
    def deferred(
        cls,
        key: QuotaKey,
        estimate_tokens: int,
        resume_at: datetime,
        *,
        dimension: QuotaDimension | None = None,
        window: QuotaWindow | None = None,
        reason: QuotaWaitReason = QuotaWaitReason.PROVIDER_QUOTA,
    ) -> "QuotaAdmission":
        """The call must not go out before ``resume_at``, for ``reason``."""
        return cls(
            key=key,
            estimate_tokens=estimate_tokens,
            outcome=AdmissionOutcome.DEFERRED,
            resume_at=resume_at,
            dimension=dimension,
            window=window,
            reason=reason,
        )

    @classmethod
    def too_large(cls, key: QuotaKey, estimate_tokens: int, limit: int) -> "QuotaAdmission":
        """The call can never be admitted: ``estimate_tokens`` exceeds the per-minute ``limit``."""
        return cls(
            key=key,
            estimate_tokens=estimate_tokens,
            outcome=AdmissionOutcome.TOO_LARGE,
            dimension=QuotaDimension.TOKENS,
            window=QuotaWindow.MINUTE,
            limit=limit,
        )


class QuotaGate(ABC):
    """Admits provider calls against an account's quota and learns from every provider answer."""

    @abstractmethod
    async def admit(
        self, key: QuotaKey, estimate_tokens: int, *, hold_seconds: float | None = None
    ) -> QuotaAdmission:
        """
        Ask whether a call of ``estimate_tokens`` may go out now, and hold its budget if so.

        Args:
            key (QuotaKey): The account-and-model quota the call is counted against.
            estimate_tokens (int): The call's token estimate (prompt, expected completion, images).
            hold_seconds (float | None): The longest the call may stay in flight; a granted call's
                budget is held at least that long when it is never settled. None = the gate's own.

        Returns:
            QuotaAdmission: Granted (with a reservation to settle), deferred to ``resume_at``, or
                too large (the estimate exceeds the per-minute token limit the gate knows of):
                never retry it.
        """

    @abstractmethod
    async def observe(
        self,
        admission: QuotaAdmission,
        headers: RateLimitHeaders,
        usage: QuotaUsage | None,
    ) -> None:
        """
        Settle an admitted call the provider answered, success or refusal.

        Args:
            admission (QuotaAdmission): The admission the call went out with.
            headers (RateLimitHeaders): The provider's quota state from the response headers.
            usage (QuotaUsage | None): What the call consumed; None for a refusal (not counted).
        """

    @abstractmethod
    async def release(self, admission: QuotaAdmission) -> None:
        """
        Settle an admitted call that got no answer (timeout, transport error, cancellation).

        Args:
            admission (QuotaAdmission): The admission the call went out with.
        """


class NoOpQuotaGate(QuotaGate):
    """The default when nothing is installed: every call is admitted, nothing is recorded."""

    async def admit(
        self, key: QuotaKey, estimate_tokens: int, *, hold_seconds: float | None = None
    ) -> QuotaAdmission:
        """Admit immediately."""
        _ = hold_seconds
        return QuotaAdmission.granted(key, estimate_tokens)

    async def observe(
        self,
        admission: QuotaAdmission,
        headers: RateLimitHeaders,
        usage: QuotaUsage | None,
    ) -> None:
        """Nothing to record."""
        _ = (admission, headers, usage)

    async def release(self, admission: QuotaAdmission) -> None:
        """Nothing to release."""
        _ = admission


class QuotaGateRegistry:
    """Process-wide holder of the active quota gate, installed once at the process edge."""

    _active: QuotaGate = NoOpQuotaGate()

    @classmethod
    def current(cls) -> QuotaGate:
        """The installed gate, or the no-op default."""
        return cls._active

    @classmethod
    def install(cls, gate: QuotaGate) -> None:
        """Install the process-wide gate (process startup)."""
        cls._active = gate

    @classmethod
    def reset(cls) -> None:
        """Restore the no-op default (process shutdown, test isolation)."""
        cls._active = NoOpQuotaGate()


__all__ = ["NoOpQuotaGate", "QuotaAdmission", "QuotaGate", "QuotaGateRegistry"]
