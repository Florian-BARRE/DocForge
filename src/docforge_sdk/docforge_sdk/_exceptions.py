# ====== Code Summary ======
# The public exception hierarchy for the SDK. Every failure a caller can catch descends from
# ``DocForgeError``. Transport-level failures (no connection, timeout) and HTTP error statuses map to
# dedicated subclasses so callers can branch on failure kind without inspecting raw httpx objects.
# A 503 whose error code is ``provider_quota_exhausted`` (a search the collection's provider refuses
# until its quota resets) is its own subclass carrying when to retry.

# ====== Standard Library Imports ======
from datetime import datetime
from typing import Any

# ====== Third-Party Library Imports ======
import httpx


class DocForgeError(Exception):
    """Base class for every error raised by the DocForge SDK."""


class APIConnectionError(DocForgeError):
    """Raised when the API could not be reached (DNS, refused connection, network drop)."""


class APITimeoutError(APIConnectionError):
    """Raised when a request exceeded the configured timeout before a response arrived."""


class APIStatusError(DocForgeError):
    """
    Raised when the API returned a 4xx/5xx HTTP status.

    Attributes:
        status_code (int): The HTTP status code returned by the API.
        body (Any): The parsed response body (JSON when decodable, else raw text) — an opaque,
            server-shaped error payload.
    """

    def __init__(self, message: str, *, status_code: int, body: Any) -> None:
        """
        Initialize the status error with the failing code and response body.

        Args:
            message (str): Human-readable summary of the failure.
            status_code (int): The HTTP status code returned by the API.
            body (Any): The parsed response body (opaque server error payload).
        """
        super().__init__(message)
        self.status_code: int = status_code
        self.body: Any = body


class AuthError(APIStatusError):
    """Raised on 401 (unauthenticated) or 403 (unauthorized) responses."""


class NotFoundError(APIStatusError):
    """Raised on 404 responses (the target resource does not exist)."""


class ConflictError(APIStatusError):
    """Raised on 409 responses (the request conflicts with the resource's current state)."""


class UnprocessableError(APIStatusError):
    """Raised on 422 responses (the request body failed server-side validation)."""


class ProviderQuotaExhaustedError(APIStatusError):
    """
    Raised on a 503 ``provider_quota_exhausted``: the collection's provider quota is used up.

    Distinct from the ingestion queue's 429 ``queue_saturated``: retrying sooner than
    ``retry_after_seconds`` is refused again.

    Attributes:
        resume_at (datetime | None): When the provider accepts calls again (None when unreadable).
        retry_after_seconds (int | None): The ``Retry-After`` the API sent, in seconds.
        scope (dict[str, str]): What the quota is about (``model``, ``dimension``, ``window``).
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        body: Any,
        retry_after_seconds: int | None = None,
    ) -> None:
        """
        Initialize the error from the response's body and its ``Retry-After``.

        Args:
            message (str): Human-readable summary.
            status_code (int): The HTTP status code (503).
            body (Any): The decoded response body (``{"detail": {code, resume_at, scope, ...}}``).
            retry_after_seconds (int | None): The parsed ``Retry-After`` header.
        """
        super().__init__(message, status_code=status_code, body=body)
        detail = _error_detail(body)
        self.retry_after_seconds: int | None = retry_after_seconds
        self.resume_at: datetime | None = _parse_instant(detail.get("resume_at"))
        scope = detail.get("scope")
        self.scope: dict[str, str] = (
            {str(key): str(value) for key, value in scope.items()}
            if isinstance(scope, dict)
            else {}
        )


_PROVIDER_QUOTA_EXHAUSTED = "provider_quota_exhausted"


def _error_detail(body: Any) -> dict[str, Any]:
    """The structured ``detail`` object of an API error body, or {} when it has none."""
    detail = body.get("detail") if isinstance(body, dict) else None
    return detail if isinstance(detail, dict) else {}


def _parse_instant(value: Any) -> datetime | None:
    """An ISO-8601 instant, or None when absent or malformed."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _retry_after(response: httpx.Response) -> int | None:
    """The ``Retry-After`` header in whole seconds, or None when absent or not a number."""
    raw = response.headers.get("Retry-After")
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


# Maps an HTTP status code to the most specific exception class for it.
_STATUS_TO_EXCEPTION: dict[int, type[APIStatusError]] = {
    401: AuthError,
    403: AuthError,
    404: NotFoundError,
    409: ConflictError,
    422: UnprocessableError,
}


def exception_from_response(response: httpx.Response) -> APIStatusError:
    """
    Build the most specific ``APIStatusError`` for an errored HTTP response.

    Args:
        response (httpx.Response): The response whose status is 4xx/5xx.

    Returns:
        APIStatusError: A ``NotFoundError`` / ``AuthError`` / ``ConflictError`` /
        ``UnprocessableError`` when the status is recognised, else a plain ``APIStatusError``.
    """
    # 1. Decode the body as JSON when possible; fall back to raw text for non-JSON errors.
    try:
        body: Any = response.json()
    except ValueError:
        body = response.text

    # 2. A provider quota refusal is told apart by its error code, and says when to retry.
    message = f"API request failed with status {response.status_code}"
    if _error_detail(body).get("code") == _PROVIDER_QUOTA_EXHAUSTED:
        return ProviderQuotaExhaustedError(
            message,
            status_code=response.status_code,
            body=body,
            retry_after_seconds=_retry_after(response),
        )
    # 3. Pick the dedicated subclass for this status, defaulting to the generic status error.
    exception_class = _STATUS_TO_EXCEPTION.get(response.status_code, APIStatusError)
    return exception_class(message, status_code=response.status_code, body=body)


__all__ = [
    "DocForgeError",
    "APIConnectionError",
    "APITimeoutError",
    "APIStatusError",
    "AuthError",
    "NotFoundError",
    "ConflictError",
    "UnprocessableError",
    "ProviderQuotaExhaustedError",
    "exception_from_response",
]
