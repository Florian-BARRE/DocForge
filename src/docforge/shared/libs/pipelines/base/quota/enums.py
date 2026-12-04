# ====== Code Summary ======
# The closed sets of the provider-quota primitives: which budget a limit counts (requests or tokens),
# which window it resets over (minute or day), and the class a provider refusal falls into. Kept in
# their own module so the header parser, the refusal classifier and the gate share one spelling. Also
# the quota mode a node's policy sets (off or headers).

# ====== Standard Library Imports ======
from enum import StrEnum


class QuotaDimension(StrEnum):
    """
    The budget a provider limit counts.

    Attributes:
        REQUESTS: Calls per window (RPM / RPD).
        TOKENS: Tokens per window (TPM / TPD).
    """

    REQUESTS = "requests"
    TOKENS = "tokens"


class QuotaWindow(StrEnum):
    """
    The period a provider limit resets over.

    Attributes:
        MINUTE: A per-minute limit (RPM, TPM): its reset is at most a minute away.
        DAY: A per-day limit (RPD, TPD): its reset can be hours away.
    """

    MINUTE = "minute"
    DAY = "day"


class RefusalClass(StrEnum):
    """
    What a provider refusal means for the caller, and therefore what it must do next.

    Attributes:
        QUOTA_SHORT: A quota refusal whose reset is near: wait in place, then try again.
        QUOTA_LONG: A quota refusal whose reset is far: suspend the run until the reset.
        PROVIDER_BUSY: The provider is overloaded (503 with ``Retry-After``), not the caller's quota:
            wait as told; the call was not counted.
        REQUEST_TOO_LARGE: The request alone exceeds the per-minute token limit: it will be refused
            at every reset, so waiting is pointless and the call fails at once.
        TRANSIENT: A timeout, a transport error or a 5xx: the existing bounded retries apply.
        PERMANENT: Any other 4xx (authentication, bad request): fail at once.
        BILLING: A permanent refusal for the account's credit or a spending or usage limit (the
            error body's ``error.code``, e.g. ``credit_balance_exhausted``, or its ``error.type``
            ``insufficient_quota`` says so, even on a 429): no reset restores it, so it fails at
            once and never waits.
    """

    QUOTA_SHORT = "quota_short"
    QUOTA_LONG = "quota_long"
    PROVIDER_BUSY = "provider_busy"
    REQUEST_TOO_LARGE = "request_too_large"
    TRANSIENT = "transient"
    PERMANENT = "permanent"
    BILLING = "billing"


class AdmissionOutcome(StrEnum):
    """
    The quota gate's answer to one call.

    Attributes:
        GRANTED: The call may go out now; its budget is held until it is settled.
        DEFERRED: The call must not go out before a known instant (the binding budget's reset).
        TOO_LARGE: The call can never be admitted: its estimate exceeds the per-minute token limit,
            so it would be refused at every reset. The caller fails it at once, never waits.
    """

    GRANTED = "granted"
    DEFERRED = "deferred"
    TOO_LARGE = "too_large"


class QuotaWaitReason(StrEnum):
    """
    Why a call (and the run behind it) must wait: the fixed reason code a parked job records.

    A closed, public set: it names no provider, URL, key or provider message, so it can be stored on
    the job row and served as is.

    Attributes:
        PROVIDER_QUOTA: The account's quota for the model is used up until its window resets.
        PROVIDER_BUSY: The provider is overloaded and asked for a delay (503 with ``Retry-After``).
        SCHEDULE_WINDOW: The node may call its provider only inside its allowed hours, which are
            closed now: the call waits for their next opening.
    """

    PROVIDER_QUOTA = "provider_quota"
    PROVIDER_BUSY = "provider_busy"
    SCHEDULE_WINDOW = "schedule_window"


class WaitScopeKey(StrEnum):
    """
    The keys a parked job's wait scope may hold: the closed set written and served.

    Attributes:
        MODEL: The model name configured on the node (a short name, never a URL).
        DIMENSION: The budget that ran out (a ``QuotaDimension`` value).
        WINDOW: The window it resets over (a ``QuotaWindow`` value).
    """

    MODEL = "model"
    DIMENSION = "dimension"
    WINDOW = "window"


class QuotaMode(StrEnum):
    """
    Whether a node's provider calls are quota-aware.

    Attributes:
        OFF: Today's behaviour: the SDK retries a refusal as configured, then the node fails.
        HEADERS: Quota-aware: the provider's rate-limit headers drive the shared budget, a refusal
            waits in place or suspends the run, and a billing refusal fails at once.
    """

    OFF = "off"
    HEADERS = "headers"


__all__ = [
    "AdmissionOutcome",
    "QuotaDimension",
    "QuotaMode",
    "QuotaWaitReason",
    "QuotaWindow",
    "RefusalClass",
    "WaitScopeKey",
]
