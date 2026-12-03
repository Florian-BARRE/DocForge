# ====== Code Summary ======
# ProviderRefusalClassifier — turns one failed provider call (its HTTP status, or none for a timeout /
# transport error, plus its parsed rate-limit headers and the caller's token estimate) into a
# RefusalVerdict: the RefusalClass, how long to wait, which budget and window bind, and whether the
# wait is short enough to happen in place or long enough to suspend the run. Pure and stateless: the
# escalations that need history (a 429 repeated after its wait, a header-less 429 repeated until a
# long wait, two 429s on a full token window meaning the request alone is too large) belong to the
# caller that keeps it.
#
#   4xx whose body code or type is a billing one           → BILLING (never waits)
#   429, a reported limit of zero (no access to the model) → PERMANENT
#   429, request larger than the per-minute token limit    → REQUEST_TOO_LARGE (never waits)
#   429, wait ≤ max_inline_wait_seconds (or no hint)       → QUOTA_SHORT
#   429, wait >  max_inline_wait_seconds                   → QUOTA_LONG (suspends)
#   503 with Retry-After                                   → PROVIDER_BUSY (suspends past the budget)
#   no status (timeout, transport), 408, 5xx               → TRANSIENT
#   any other 4xx                                          → PERMANENT
#
# Which budget binds a 429: an exhausted one (nothing left, or fewer tokens left than the estimate),
# the latest reset among them. When none looks exhausted, the provider most likely refused the prompt
# for its size against the remaining tokens (it counts with its own tokenizer, our estimate is
# approximate): the token window binds, else the request window, the only other. Retrying early
# costs nothing (a refused call is not counted) while a wrong suspension costs hours. Every wait has
# a floor of MIN_WAIT_SECONDS, so a ``0s`` reset never turns into a hot retry loop.
#
# The error body comes first: an OpenAI-compatible provider answers an account without credit or past
# a spending or usage limit with a 429 whose ``error.code`` names the cause (BILLING_ERROR_CODES) and
# whose ``error.type`` can be ``insufficient_quota`` (BILLING_ERROR_TYPES). Its rate-limit headers
# can look like a quota wait, but no reset restores credit: such a 4xx is BILLING and fails at once,
# whatever its headers. Both fields come from an untrusted body: a value that is not a string (some
# providers put the HTTP status in ``error.code``) counts as absent.

# ====== Standard Library Imports ======
from dataclasses import dataclass

# ====== Internal Project Imports ======
from .enums import QuotaDimension, QuotaWindow, RefusalClass
from .rate_limit_headers import RateLimitHeaders, RateLimitWindow

# The longest wait spent in place before a run is suspended instead (study default: 90 s).
DEFAULT_MAX_INLINE_WAIT_SECONDS = 90.0
# The shortest wait a verdict ever asks for: a reset announced at 0 s is already elapsed or rounding.
MIN_WAIT_SECONDS = 1.0

# Error-body codes (``error.code``) that mean the account has no credit left or reached a spending or
# usage limit. The first five are the ones OpenAI documents today:
# https://developers.openai.com/api/docs/guides/error-codes and
# https://help.openai.com/en/articles/6614457 ("For billing-related errors, inspect ``error.code``").
# The last two are legacy values still sent by older deployments and compatible providers.
# Compared case- and space-insensitively.
BILLING_ERROR_CODES = frozenset(
    {
        "credit_balance_exhausted",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
        "insufficient_quota",
        "billing_hard_limit_reached",
    }
)
# Error-body types (``error.type``) with the same meaning: the same pages say the broader type of a
# billing error "can still be ``insufficient_quota``", so a provider that sets only the type is caught.
BILLING_ERROR_TYPES = frozenset({"insufficient_quota"})

_TOO_MANY_REQUESTS = 429
_SERVICE_UNAVAILABLE = 503
_REQUEST_TIMEOUT = 408


@dataclass(frozen=True, slots=True)
class RefusalVerdict:
    """
    What a refused provider call means and what the caller does next.

    Attributes:
        refusal_class (RefusalClass): The class of the refusal.
        wait_seconds (float | None): How long to wait before the next attempt (at least
            ``MIN_WAIT_SECONDS``); None when the provider gave no hint (the caller's own backoff
            applies) or when waiting is pointless.
        dimension (QuotaDimension | None): The budget that binds, when known.
        window (QuotaWindow | None): The window of that budget, when known.
        suspends (bool): The wait is longer than the in-place budget: suspend the run until it ends.
    """

    refusal_class: RefusalClass
    wait_seconds: float | None = None
    dimension: QuotaDimension | None = None
    window: QuotaWindow | None = None
    suspends: bool = False


class ProviderRefusalClassifier:
    """Classifies provider refusals; one instance per quota policy (its in-place wait budget)."""

    def __init__(
        self,
        *,
        max_inline_wait_seconds: float = DEFAULT_MAX_INLINE_WAIT_SECONDS,
        minute_token_limit: int | None = None,
    ) -> None:
        """
        Args:
            max_inline_wait_seconds (float): The longest wait spent in place; beyond it the verdict
                suspends the run.
            minute_token_limit (int | None): The provider's per-minute token limit when the
                configuration declares it; used when the headers describe the day window instead.

        Raises:
            ValueError: A negative wait budget or a non-positive token limit.
        """
        if max_inline_wait_seconds < 0:
            raise ValueError("max_inline_wait_seconds must be >= 0.")
        if minute_token_limit is not None and minute_token_limit <= 0:
            raise ValueError("minute_token_limit must be > 0 when set.")
        self._max_inline = max_inline_wait_seconds
        self._minute_token_limit = minute_token_limit

    def classify(
        self,
        status_code: int | None,
        headers: RateLimitHeaders,
        *,
        estimate_tokens: int | None = None,
        error_code: object = None,
        error_type: object = None,
    ) -> RefusalVerdict:
        """
        Classify one failed provider call.

        Args:
            status_code (int | None): The HTTP status, None for a timeout or a transport error.
            headers (RateLimitHeaders): The parsed headers of the response (empty when none).
            estimate_tokens (int | None): The caller's token estimate of the refused request.
            error_code (object): ``error.code`` of the error body, as decoded. Only compared
                against ``BILLING_ERROR_CODES``; a value that is not a string counts as absent;
                never echoed in the verdict.
            error_type (object): ``error.type`` of the error body, as decoded. Only compared
                against ``BILLING_ERROR_TYPES``, with the same rules.

        Returns:
            RefusalVerdict: The class, the wait and its scope.

        Raises:
            ValueError: ``status_code`` is not an error status (below 400): it is not a refusal.
        """
        if status_code is None or status_code == _REQUEST_TIMEOUT or status_code >= 500:
            if status_code == _SERVICE_UNAVAILABLE and headers.retry_after_seconds is not None:
                return self._busy(headers.retry_after_seconds)
            return RefusalVerdict(RefusalClass.TRANSIENT)
        if status_code < 400:
            raise ValueError(f"HTTP {status_code} is not a provider refusal.")
        if self._is_billing(error_code, error_type):
            return RefusalVerdict(RefusalClass.BILLING)
        if status_code == _TOO_MANY_REQUESTS:
            return self._quota(headers, estimate_tokens)
        return RefusalVerdict(RefusalClass.PERMANENT)

    def exceeds_minute_limit(self, estimate_tokens: int | None, headers: RateLimitHeaders) -> bool:
        """
        Whether a request of ``estimate_tokens`` can never fit the per-minute token limit.

        Usable before a call as well as on a 429: such a request is refused at every reset. A limit
        of zero is not a size problem (no access to the model at all) and never answers True.

        Args:
            estimate_tokens (int | None): The request's token estimate; None → unknown, never too large.
            headers (RateLimitHeaders): The last known headers for the same account and model.

        Returns:
            bool: True when the estimate exceeds the per-minute limit, from the headers when they
                describe the minute window, else from the declared limit.
        """
        if estimate_tokens is None:
            return False
        tokens = headers.tokens
        if tokens is not None and tokens.window is QuotaWindow.MINUTE:
            return not tokens.denies_access and estimate_tokens > tokens.limit
        return self._minute_token_limit is not None and estimate_tokens > self._minute_token_limit

    def _quota(self, headers: RateLimitHeaders, estimate_tokens: int | None) -> RefusalVerdict:
        """A 429: no access, too large, or a quota wait bound by the binding budget's reset."""
        denied = next((window for window in headers.windows if window.denies_access), None)
        if denied is not None:
            return RefusalVerdict(
                RefusalClass.PERMANENT, dimension=denied.dimension, window=denied.window
            )
        if self.exceeds_minute_limit(estimate_tokens, headers):
            return RefusalVerdict(
                RefusalClass.REQUEST_TOO_LARGE,
                dimension=QuotaDimension.TOKENS,
                window=QuotaWindow.MINUTE,
            )
        binding = self._binding_window(headers, estimate_tokens)
        wait = binding.reset_seconds if binding is not None else None
        if headers.retry_after_seconds is not None and (
            wait is None or headers.retry_after_seconds > wait
        ):
            wait = headers.retry_after_seconds
        if wait is None:
            return RefusalVerdict(RefusalClass.QUOTA_SHORT)
        wait = max(wait, MIN_WAIT_SECONDS)
        suspends = wait > self._max_inline
        return RefusalVerdict(
            RefusalClass.QUOTA_LONG if suspends else RefusalClass.QUOTA_SHORT,
            wait_seconds=wait,
            dimension=binding.dimension if binding is not None else None,
            window=binding.window if binding is not None else None,
            suspends=suspends,
        )

    def _busy(self, retry_after_seconds: float) -> RefusalVerdict:
        """A 503 with ``Retry-After``: the provider is overloaded; the call was not counted."""
        wait = max(retry_after_seconds, MIN_WAIT_SECONDS)
        return RefusalVerdict(
            RefusalClass.PROVIDER_BUSY, wait_seconds=wait, suspends=wait > self._max_inline
        )

    @staticmethod
    def _is_billing(error_code: object, error_type: object) -> bool:
        """Whether the error body's code or type says the account has no credit or hit a limit."""

        def normalised(value: object) -> str | None:
            return value.strip().lower() if isinstance(value, str) else None

        return (
            normalised(error_code) in BILLING_ERROR_CODES
            or normalised(error_type) in BILLING_ERROR_TYPES
        )

    @staticmethod
    def _binding_window(
        headers: RateLimitHeaders, estimate_tokens: int | None
    ) -> RateLimitWindow | None:
        """
        The budget that refused the call (see the module header for the rule).

        An exhausted budget binds, the latest reset among several. With none exhausted, the token
        window binds (a prompt refused for its size), else the request window when it is the only
        one reported.
        """
        exhausted = [
            window
            for window in headers.windows
            if window.exhausted
            or (
                window.dimension is QuotaDimension.TOKENS
                and estimate_tokens is not None
                and window.remaining < estimate_tokens
            )
        ]
        if exhausted:
            return max(exhausted, key=lambda window: window.reset_seconds)
        return headers.tokens or headers.requests


__all__ = [
    "BILLING_ERROR_CODES",
    "BILLING_ERROR_TYPES",
    "DEFAULT_MAX_INLINE_WAIT_SECONDS",
    "MIN_WAIT_SECONDS",
    "ProviderRefusalClassifier",
    "RefusalVerdict",
]
