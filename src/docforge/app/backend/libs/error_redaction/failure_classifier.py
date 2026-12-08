# ====== Code Summary ======
# FailureCategoryClassifier — maps a stored failure class name (``job.error_type``: an exception
# class name, or a reason code a lifecycle sweep stamps) onto its public FailureCategory. The name is
# the main input, with the job's status: a CANCELLED job is ``cancelled`` whatever the cancel path
# recorded (a forced cancel stores no class name). The stored message is never parsed, so nothing it
# carries can leak into the category. An unknown name falls back to INTERNAL.

# ====== Local Project Imports ======
from .failure_category import FailureCategory

# Explicit name → category table. Project errors, the reason codes the reaper and the cancel path
# stamp, and the transport / provider SDK errors the nodes let through (httpx, openai). A LangChain
# chat model re-raises the openai errors as its own subclasses (langchain_openai's ``OpenAI*Error``):
# each is listed with the category of its openai base, so a job failed through LangChain is served
# its provider category, not ``internal`` (a structure test pins the pairing).
_BY_ERROR_TYPE: dict[str, FailureCategory] = {
    # Provider unreachable / not ready.
    "PreflightError": FailureCategory.PROVIDER_UNREACHABLE,
    "EndpointUnreachableError": FailureCategory.PROVIDER_UNREACHABLE,
    "EndpointNotReadyError": FailureCategory.PROVIDER_UNREACHABLE,
    "EndpointStartingError": FailureCategory.PROVIDER_UNREACHABLE,
    "ModelServerUnavailableError": FailureCategory.PROVIDER_UNREACHABLE,
    "ConnectError": FailureCategory.PROVIDER_UNREACHABLE,
    "ReadError": FailureCategory.PROVIDER_UNREACHABLE,
    "NetworkError": FailureCategory.PROVIDER_UNREACHABLE,
    "RemoteProtocolError": FailureCategory.PROVIDER_UNREACHABLE,
    "APIConnectionError": FailureCategory.PROVIDER_UNREACHABLE,
    "OpenAIConnectionError": FailureCategory.PROVIDER_UNREACHABLE,
    # Credentials refused.
    "EndpointAuthError": FailureCategory.PROVIDER_AUTH_FAILED,
    "AuthenticationError": FailureCategory.PROVIDER_AUTH_FAILED,
    "PermissionDeniedError": FailureCategory.PROVIDER_AUTH_FAILED,
    "OpenAIAuthenticationError": FailureCategory.PROVIDER_AUTH_FAILED,
    "OpenAIPermissionDeniedError": FailureCategory.PROVIDER_AUTH_FAILED,
    "ProviderQuotaDeniedError": FailureCategory.PROVIDER_AUTH_FAILED,
    # Provider refusals no wait lifts (quota-aware calls).
    "ProviderBillingError": FailureCategory.PROVIDER_BILLING,
    "ProviderRequestTooLargeError": FailureCategory.PROVIDER_REQUEST_TOO_LARGE,
    # Provider overloaded / rate-limited.
    "RateLimitError": FailureCategory.PROVIDER_BUSY,
    "OpenAIRateLimitError": FailureCategory.PROVIDER_BUSY,
    "QueryEncodeError": FailureCategory.PROVIDER_BUSY,
    "InternalServerError": FailureCategory.PROVIDER_BUSY,
    "OpenAIAPIError": FailureCategory.PROVIDER_BUSY,
    # Time limits.
    "TimeoutError": FailureCategory.TIMEOUT,
    "ConnectTimeout": FailureCategory.TIMEOUT,
    "ReadTimeout": FailureCategory.TIMEOUT,
    "WriteTimeout": FailureCategory.TIMEOUT,
    "PoolTimeout": FailureCategory.TIMEOUT,
    "APITimeoutError": FailureCategory.TIMEOUT,
    "OpenAITimeoutError": FailureCategory.TIMEOUT,
    "ProviderSlotTimeout": FailureCategory.TIMEOUT,
    "job_timeout_exceeded": FailureCategory.TIMEOUT,
    # A model answer that could not be used (structured generation).
    "LengthFinishReasonError": FailureCategory.OUTPUT_TRUNCATED,
    "GenerationTruncatedError": FailureCategory.OUTPUT_TRUNCATED,
    "GenerationRepetitionError": FailureCategory.OUTPUT_REPETITION,
    "OutputParserException": FailureCategory.INVALID_OUTPUT,
    "JSONDecodeError": FailureCategory.INVALID_OUTPUT,
    "APIResponseValidationError": FailureCategory.INVALID_OUTPUT,
    # Cancellation.
    "CancelledError": FailureCategory.CANCELLED,
    "JobCancelledError": FailureCategory.CANCELLED,
    # Stored configuration.
    "BlobNormalizationError": FailureCategory.INVALID_CONFIGURATION,
    "SearchBlobNormalizationError": FailureCategory.INVALID_CONFIGURATION,
    "BlobValidationError": FailureCategory.INVALID_CONFIGURATION,
    "BuildError": FailureCategory.INVALID_CONFIGURATION,
    "ResolutionError": FailureCategory.INVALID_CONFIGURATION,
    "EndpointIncompatibleError": FailureCategory.INVALID_CONFIGURATION,
    # The document itself.
    "ParseSubprocessError": FailureCategory.DOCUMENT_UNPROCESSABLE,
    "ParseMemoryExceededError": FailureCategory.DOCUMENT_UNPROCESSABLE,
    # A stage past its max_failed_ratio (the engine's ForEach limit).
    "ItemFailureLimitExceeded": FailureCategory.TOO_MANY_ITEM_FAILURES,
    # Lifecycle.
    "worker_killed": FailureCategory.WORKER_INTERRUPTED,
    "lost_from_queue": FailureCategory.WORKER_INTERRUPTED,
    "provider_quota_wait_expired": FailureCategory.PROVIDER_QUOTA_WAIT_EXPIRED,
    "provider_quota_no_progress": FailureCategory.PROVIDER_QUOTA_NO_PROGRESS,
    "rebuild_incomplete": FailureCategory.INCOMPLETE,
    "schema_downgraded": FailureCategory.INCOMPLETE,
}

# The job status whose failure is a cancellation, whatever class name (if any) was recorded.
_CANCELLED_STATUS = "cancelled"


class FailureCategoryClassifier:
    """Static classification of a stored failure class name into its public category."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        """Block instantiation — this is a static-only helper class."""
        raise TypeError(
            "FailureCategoryClassifier is a static-only class and cannot be instantiated."
        )

    @staticmethod
    def from_error_type(error_type: str | None, status: str | None = None) -> FailureCategory:
        """
        Return the public category of a stored failure.

        Args:
            error_type (str | None): The exception class name or reason code (``job.error_type``);
                None when the failure recorded no class.
            status (str | None): The job's status value; ``cancelled`` wins over the class name.

        Returns:
            FailureCategory: The matching category, INTERNAL for an unknown or missing name.
        """
        # 1. A cancelled job is a cancellation, whichever path recorded it (with or without a class).
        if status == _CANCELLED_STATUS:
            return FailureCategory.CANCELLED
        # 2. An exact name match only: the stored message is never read.
        if error_type is None:
            return FailureCategory.INTERNAL
        return _BY_ERROR_TYPE.get(error_type, FailureCategory.INTERNAL)


__all__ = ["FailureCategoryClassifier"]
