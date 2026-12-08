# ====== Code Summary ======
# FailureCategory — the closed set of PUBLIC failure categories the API serves in place of a raw
# exception text to a caller without read_technical. Each category carries one fixed, input-free
# label: a provider message, an internal URL or a file path can never reach a response through it.
# The raw text stays in the server logs (and on the read_technical surface).

# ====== Standard Library Imports ======
from enum import StrEnum


class FailureCategory(StrEnum):
    """
    The public category of a failure, with its fixed human-readable label.

    Attributes:
        PROVIDER_UNREACHABLE: A provider the pipeline calls could not be reached or is not ready.
        PROVIDER_AUTH_FAILED: A provider refused the configured credentials.
        PROVIDER_BUSY: A provider is overloaded or rate-limited; a later retry may succeed.
        PROVIDER_QUOTA_WAIT_EXPIRED: The job waited for a provider quota longer than allowed.
        PROVIDER_QUOTA_NO_PROGRESS: The job waited for a provider quota several times in a row
            without getting any further.
        PROVIDER_BILLING: A provider refused the call for the account's credit or a spending limit;
            no wait restores it.
        PROVIDER_REQUEST_TOO_LARGE: A request exceeds the provider's per-minute token limit, so it
            can never be admitted.
        TIMEOUT: The work exceeded its time limit.
        OUTPUT_TRUNCATED: A model's answer hit its output-token limit before it was complete.
        OUTPUT_REPETITION: A model's answer kept repeating itself and was stopped early.
        INVALID_OUTPUT: A model's answer could not be read as the expected structure.
        CANCELLED: The work was cancelled.
        INVALID_CONFIGURATION: The collection's stored pipeline configuration is invalid.
        DOCUMENT_UNPROCESSABLE: The document itself could not be processed (parsing failed).
        TOO_MANY_ITEM_FAILURES: More items of a stage failed than its max_failed_ratio allows.
        WORKER_INTERRUPTED: The worker running the job stopped before it finished.
        INCOMPLETE: The work ended without completing and must be run again.
        INTERNAL: Any other failure.
    """

    PROVIDER_UNREACHABLE = "provider_unreachable"
    PROVIDER_AUTH_FAILED = "provider_auth_failed"
    PROVIDER_BUSY = "provider_busy"
    PROVIDER_QUOTA_WAIT_EXPIRED = "provider_quota_wait_expired"
    PROVIDER_QUOTA_NO_PROGRESS = "provider_quota_no_progress"
    PROVIDER_BILLING = "provider_billing"
    PROVIDER_REQUEST_TOO_LARGE = "provider_request_too_large"
    TIMEOUT = "timeout"
    OUTPUT_TRUNCATED = "output_truncated"
    OUTPUT_REPETITION = "output_repetition"
    INVALID_OUTPUT = "invalid_output"
    CANCELLED = "cancelled"
    INVALID_CONFIGURATION = "invalid_configuration"
    DOCUMENT_UNPROCESSABLE = "document_unprocessable"
    TOO_MANY_ITEM_FAILURES = "too_many_item_failures"
    WORKER_INTERRUPTED = "worker_interrupted"
    INCOMPLETE = "incomplete"
    INTERNAL = "internal"

    @property
    def label(self) -> str:
        """The fixed, input-free sentence served for this category."""
        return _LABELS[self]


# One fixed sentence per category (input-free by construction).
_LABELS: dict[FailureCategory, str] = {
    FailureCategory.PROVIDER_UNREACHABLE: "A provider the pipeline calls could not be reached.",
    FailureCategory.PROVIDER_AUTH_FAILED: "A provider refused the configured credentials.",
    FailureCategory.PROVIDER_BUSY: "A provider is overloaded or rate-limited.",
    FailureCategory.PROVIDER_QUOTA_WAIT_EXPIRED: (
        "A provider's quota stayed exhausted longer than the longest allowed wait."
    ),
    FailureCategory.PROVIDER_QUOTA_NO_PROGRESS: (
        "A provider's quota ran out again and again before the job could get any further."
    ),
    FailureCategory.PROVIDER_BILLING: (
        "A provider refused the call for the account's credit or spending limit."
    ),
    FailureCategory.PROVIDER_REQUEST_TOO_LARGE: (
        "A request exceeds the provider's per-minute token limit."
    ),
    FailureCategory.TIMEOUT: "The work exceeded its time limit.",
    FailureCategory.OUTPUT_TRUNCATED: (
        "A model's answer hit its output-token limit before it was complete."
    ),
    FailureCategory.OUTPUT_REPETITION: (
        "A model's answer kept repeating itself and was stopped early."
    ),
    FailureCategory.INVALID_OUTPUT: (
        "A model's answer could not be read as the expected structure."
    ),
    FailureCategory.CANCELLED: "The work was cancelled.",
    FailureCategory.INVALID_CONFIGURATION: "The collection's pipeline configuration is invalid.",
    FailureCategory.DOCUMENT_UNPROCESSABLE: "The document could not be processed.",
    FailureCategory.TOO_MANY_ITEM_FAILURES: (
        "More items of a stage failed than its max_failed_ratio allows."
    ),
    FailureCategory.WORKER_INTERRUPTED: "The worker stopped before the job finished.",
    FailureCategory.INCOMPLETE: "The work did not complete and must be run again.",
    FailureCategory.INTERNAL: "An internal error occurred.",
}


__all__ = ["FailureCategory"]
