# ====== Code Summary ======
# FailureCategoryClassifier — maps a stored failure class name (``job.error_type``: an exception
# class name, or a reason code a lifecycle sweep stamps) onto its public FailureCategory. The name is
# the only input: the stored message is never parsed, so nothing it carries can leak into the
# category. An unknown name falls back to INTERNAL.

# ====== Local Project Imports ======
from .failure_category import FailureCategory

# Explicit name → category table. Project errors, the reason codes the reaper and the cancel path
# stamp, and the transport / provider SDK errors the nodes let through (httpx, openai).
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
    # Credentials refused.
    "EndpointAuthError": FailureCategory.PROVIDER_AUTH_FAILED,
    "AuthenticationError": FailureCategory.PROVIDER_AUTH_FAILED,
    "PermissionDeniedError": FailureCategory.PROVIDER_AUTH_FAILED,
    # Provider overloaded / rate-limited.
    "RateLimitError": FailureCategory.PROVIDER_BUSY,
    "QueryEncodeError": FailureCategory.PROVIDER_BUSY,
    "InternalServerError": FailureCategory.PROVIDER_BUSY,
    # Time limits.
    "TimeoutError": FailureCategory.TIMEOUT,
    "ConnectTimeout": FailureCategory.TIMEOUT,
    "ReadTimeout": FailureCategory.TIMEOUT,
    "WriteTimeout": FailureCategory.TIMEOUT,
    "PoolTimeout": FailureCategory.TIMEOUT,
    "APITimeoutError": FailureCategory.TIMEOUT,
    "ProviderSlotTimeout": FailureCategory.TIMEOUT,
    "job_timeout_exceeded": FailureCategory.TIMEOUT,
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
    # Lifecycle.
    "worker_killed": FailureCategory.WORKER_INTERRUPTED,
}


class FailureCategoryClassifier:
    """Static classification of a stored failure class name into its public category."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        """Block instantiation — this is a static-only helper class."""
        raise TypeError(
            "FailureCategoryClassifier is a static-only class and cannot be instantiated."
        )

    @staticmethod
    def from_error_type(error_type: str | None) -> FailureCategory:
        """
        Return the public category of a stored failure class name.

        Args:
            error_type (str | None): The exception class name or reason code (``job.error_type``);
                None when the failure recorded no class.

        Returns:
            FailureCategory: The matching category, INTERNAL for an unknown or missing name.
        """
        # 1. An exact name match only: the stored message is never read.
        if error_type is None:
            return FailureCategory.INTERNAL
        return _BY_ERROR_TYPE.get(error_type, FailureCategory.INTERNAL)


__all__ = ["FailureCategoryClassifier"]
