# ====== Code Summary ======
# Provider-quota primitives: pure units a provider call uses to respect an account's per-model quota.
# They parse the rate-limit headers a provider sends, classify its refusals, identify a quota without
# ever holding the API key, count consumed tokens as the provider does, and define the gate seam a
# shared budget plugs into. Nothing here performs I/O or is wired into a node yet; the no-op gate keeps
# today's behaviour until an implementation is installed.

# ---------------------- Closed sets ---------------------- #
from .enums import AdmissionOutcome, QuotaDimension, QuotaWindow, RefusalClass

# ---------------------- Header parsing ---------------------- #
from .durations import MAX_RESET_SECONDS, MAX_RETRY_AFTER_SECONDS, HeaderDurations
from .rate_limit_headers import RateLimitHeaders, RateLimitWindow

# ---------------------- Refusal classification ---------------------- #
from .refusal import (
    BILLING_ERROR_CODES,
    BILLING_ERROR_TYPES,
    DEFAULT_MAX_INLINE_WAIT_SECONDS,
    MIN_WAIT_SECONDS,
    ProviderRefusalClassifier,
    RefusalVerdict,
)

# ---------------------- Quota identity and consumption ---------------------- #
from .key import QuotaKey
from .usage import QuotaUsage

# ---------------------- Gate seam ---------------------- #
from .gate import NoOpQuotaGate, QuotaAdmission, QuotaGate, QuotaGateRegistry

# ------------------- Public API ------------------- #
__all__ = [
    # closed sets
    "AdmissionOutcome",
    "QuotaDimension",
    "QuotaWindow",
    "RefusalClass",
    # header parsing
    "MAX_RESET_SECONDS",
    "MAX_RETRY_AFTER_SECONDS",
    "HeaderDurations",
    "RateLimitHeaders",
    "RateLimitWindow",
    # refusal classification
    "BILLING_ERROR_CODES",
    "BILLING_ERROR_TYPES",
    "DEFAULT_MAX_INLINE_WAIT_SECONDS",
    "MIN_WAIT_SECONDS",
    "ProviderRefusalClassifier",
    "RefusalVerdict",
    # quota identity and consumption
    "QuotaKey",
    "QuotaUsage",
    # gate seam
    "NoOpQuotaGate",
    "QuotaAdmission",
    "QuotaGate",
    "QuotaGateRegistry",
]
