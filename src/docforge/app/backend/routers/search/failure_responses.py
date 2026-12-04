# ====== Code Summary ======
# SearchFailureResponses — maps a failed search run onto its HONEST HTTP error (424 for a permanent
# config/auth fault, 503 / 504 for a transient one, 422 for an invalid stored graph) and decides the
# text each caller is served. The run's failure message carries provider text (a node's exception,
# an embedder's own message, a sidecar URL): a read_technical caller keeps it after the route's fixed
# sentence; any other caller (a search-only agent key) gets the fixed sentence and the request's
# correlation id, and the raw message goes to the logs under that same id. A search whose provider
# refused it until a known instant (its quota used up, or a busy provider naming a delay) is a 503
# that says when to retry: ``Retry-After``, ``resume_at`` and the wait's scope (codes and a model
# name only, filtered like a waiting job's).

# ====== Standard Library Imports ======
import math
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
from fastapi import HTTPException
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.observability import ConfigDumpHelpers, CorrelationContext
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.pipelines.reachability import ProbeStatus

# ====== Local Project Imports ======
from ...libs.auth import AuthPrincipal
from ...libs.error_redaction import FailureDisclosure
from ...libs.search import SearchQuotaExhausted
from ..jobs.models import JobWait

# The fixed, input-free sentence of each machine-readable search failure code.
_SENTENCES: dict[str, str] = {
    "embedder_unreachable": "The collection's query embedder could not be reached.",
    "embedder_auth_failed": "The collection's query embedder refused its credentials.",
    "embedder_overloaded": "The collection's query embedder is temporarily unavailable — retry "
    "shortly.",
    "provider_quota_exhausted": "The provider quota of the collection's query embedder is used up "
    "— retry after resume_at.",
    "search_timeout": "Search timed out.",
    "invalid_search_graph": "The collection's stored search graph is invalid — re-save its search "
    "blob.",
}


class SearchFailureResponses:
    """Static mapping of a failed search run onto its HTTP error and the caller's view of it."""

    logger = loggerplusplus.bind(identifier="SearchFailureResponses")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("SearchFailureResponses is a static-only class and cannot be instantiated.")

    @classmethod
    def __detail(cls, code: str, raw: str, principal: AuthPrincipal) -> str:
        """
        Log the raw failure under the request's correlation id, then build the served text.

        Args:
            code (str): The machine-readable failure code (a key of the fixed sentences).
            raw (str): The run's failure message (provider text).
            principal (AuthPrincipal): The authenticated caller.

        Returns:
            str: ``"<sentence> (<raw>)"`` for read_technical, else ``"<sentence> (reference: <id>)"``.
        """
        # 1. The detail always reaches the logs; the log patcher stamps the correlation id on it.
        cls.logger.warning(f"Search failed (code={code}): {ConfigDumpHelpers.redact_text(raw)}")
        # 2. The served text follows the one disclosure rule.
        sentence = _SENTENCES[code]
        return FailureDisclosure.for_principal(
            f"{sentence} ({raw})", sentence, principal, CorrelationContext.get()
        )

    @classmethod
    def encode_failure(
        cls, status: ProbeStatus, raw: str, principal: AuthPrincipal
    ) -> HTTPException:
        """
        Map a classified query-embedder probe outcome onto an HONEST encode-failure HTTP error.

        The point is that a caller can tell "fix your config" from "retry shortly": a permanent
        config/auth fault is a 424 (Failed Dependency) naming WHAT is wrong, never a transient 503.

        Mapping:
            - ``unreachable``   → 424 ``embedder_unreachable`` (dead host / transport / drifted blob).
            - ``auth_failed``   → 424 ``embedder_auth_failed`` (the endpoint rejected the credentials).
            - anything else (``ok`` / ``not_configured`` / ``skipped``) → 503 ``embedder_overloaded``
              (the embedder answered the probe, so the original failure was genuinely transient).

        Args:
            status (ProbeStatus): The query-embedder probe outcome.
            raw (str): The original encode failure message.
            principal (AuthPrincipal): The authenticated caller.

        Returns:
            HTTPException: The status-coded, machine-readable error the route raises.
        """
        # 1. Permanent config faults are a Failed-Dependency 424; a still-answering embedder means
        #    the failure was transient, a retryable 503.
        if status == ProbeStatus.UNREACHABLE:
            status_code, code = 424, "embedder_unreachable"
        elif status == ProbeStatus.AUTH_FAILED:
            status_code, code = 424, "embedder_auth_failed"
        else:
            status_code, code = 503, "embedder_overloaded"
        return HTTPException(
            status_code=status_code,
            detail={"code": code, "detail": cls.__detail(code, raw, principal)},
        )

    @classmethod
    def provider_wait(cls, exc: SearchQuotaExhausted, principal: AuthPrincipal) -> HTTPException:
        """
        The 503 of a search its provider refused until a known instant, saying when to retry.

        A used-up quota is ``provider_quota_exhausted``, distinct from the ingestion queue's
        ``429 queue_saturated``; a busy provider that named its delay keeps ``embedder_overloaded``.
        Both carry ``Retry-After`` (whole seconds, at least 1), ``resume_at`` and the scope.

        Args:
            exc (SearchQuotaExhausted): The suspended run (reason, resume_at, scope).
            principal (AuthPrincipal): The authenticated caller.

        Returns:
            HTTPException: The 503 the route raises.
        """
        code = (
            "provider_quota_exhausted"
            if exc.reason is QuotaWaitReason.PROVIDER_QUOTA
            else "embedder_overloaded"
        )
        resume_at = exc.resume_at.astimezone(UTC)
        retry_after = max(1, math.ceil((resume_at - datetime.now(UTC)).total_seconds()))
        return HTTPException(
            status_code=503,
            detail={
                "code": code,
                "detail": cls.__detail(code, str(exc), principal),
                "resume_at": resume_at.isoformat(),
                "scope": JobWait.served_scope(exc.scope),
            },
            headers={"Retry-After": str(retry_after)},
        )

    @classmethod
    def timeout(cls, raw: str, principal: AuthPrincipal) -> HTTPException:
        """The retryable 504 ``search_timeout`` of a run that blew its wall-clock cap."""
        code = "search_timeout"
        return HTTPException(
            status_code=504, detail={"code": code, "detail": cls.__detail(code, raw, principal)}
        )

    @classmethod
    def invalid_graph(cls, raw: str, principal: AuthPrincipal) -> HTTPException:
        """The 422 of a genuinely invalid stored search graph (a plain-string detail)."""
        return HTTPException(
            status_code=422, detail=cls.__detail("invalid_search_graph", raw, principal)
        )


__all__ = ["SearchFailureResponses"]
