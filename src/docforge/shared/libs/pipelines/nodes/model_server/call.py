# ====== Code Summary ======
# ModelServerCall — the ONE way a node sends a document (a PDF, an OCR crop) to a model server
# (paddle_server, mineru_server, dots_ocr_server). A model server is a single process that can die
# while it computes (an out-of-memory kill on a large document), and it keeps computing a request its
# caller gave up on (a read timeout). So a request is resent ONLY when it certainly never reached the
# server's work: the connection was never made (refused, connect or pool timeout), or the server
# answered its loading gate's 503 before reading anything. A failure after the body was sent — a read
# timeout, a connection cut mid-request, a 5xx, a busy server's 503 — is raised at once: the node fails
# and the graph's escalation takes over, instead of feeding the same document to a server that just
# died on it. A server still STARTING is waited for once (ModelServerStartup), bounded.
#
# The bound, per call: the server computes the document AT MOST ONCE (every resend follows a failure
# that never reached its work), and the requests made are at most ``max_requests`` (two rounds of
# NetworkRetry around the one startup wait, each request replayed once by the pool on a dead socket).
# It runs INSIDE a node's run(), reading config values only — no DB/S3, the pure invariant holds.

# ====== Standard Library Imports ======
from collections.abc import Awaitable, Callable
from typing import TypeVar

# ====== Third-Party Library Imports ======
import httpx

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.http_pool import HttpClientPool
from shared_libs.pipelines.nodes.retry import NetworkRetry

# ====== Local Project Imports ======
from .startup import ModelServerStartup

_Result = TypeVar("_Result")

# Failures raised before a connection carried a request: no byte of the body reached the server.
_NOT_CONNECTED: tuple[type[Exception], ...] = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
)


class ModelServerCall:
    """One document sent to a model server, resent only while it never reached the server's work.

    Args:
        startup (ModelServerStartup): The node's bounded wait for a starting server (shared by every
            call of a node run, so the wait happens at most once per run).
        base_url (str): The model server's base URL.
        timeout_seconds (float): Per-request timeout.
        max_retries (int): Resends after the first request, for failures that never reached it.
        retry_backoff_seconds (float): Base delay of NetworkRetry's backoff.
        label (str): The caller's identity ("<family> '<kind>'") named in the retry log line.
    """

    def __init__(
        self,
        *,
        startup: ModelServerStartup,
        base_url: str,
        timeout_seconds: float,
        max_retries: int,
        retry_backoff_seconds: float,
        label: str,
    ) -> None:
        self._startup = startup
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._label = label

    @staticmethod
    def never_delivered(error: Exception) -> bool:
        """Whether a failed request certainly never reached the server's work (safe to resend).

        A refused or timed-out connection, or the loading gate's 503 (answered before the request
        reached a route). Everything else may have been computed, or may still be: never resent.
        """
        if isinstance(error, _NOT_CONNECTED):
            return True
        return isinstance(error, httpx.HTTPStatusError) and ModelServerStartup.is_loading(
            error.response
        )

    def max_requests(self) -> int:
        """The most requests one ``run`` makes: 2 rounds x (1 + max_retries) x the pool's replay."""
        return 2 * (1 + self._max_retries) * 2

    async def run(self, post: Callable[[httpx.AsyncClient], Awaitable[_Result]]) -> _Result:
        """
        Send the request (``post`` on the pooled client), resending only what never reached it.

        Args:
            post (Callable[[httpx.AsyncClient], Awaitable]): One request and the read of its answer.

        Returns:
            The request's result.

        Raises:
            Exception: A failure that may have reached the server, at once; a never-delivered one
                once the retries (and the one startup wait) are spent; the wait's own error.
        """
        return await self._startup.run(
            lambda: NetworkRetry.run(
                lambda: HttpClientPool.run(
                    post, base_url=self._base_url, timeout=self._timeout_seconds
                ),
                max_retries=self._max_retries,
                retry_backoff_seconds=self._retry_backoff_seconds,
                label=self._label,
                retry_on=self.never_delivered,
            )
        )


__all__ = ["ModelServerCall"]
