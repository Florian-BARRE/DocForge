# ====== Code Summary ======
# ModelServerStartup — the ONE bounded wait for a model server that is still starting. A model server
# (bge_server, paddle_server, mineru_server, dots_ocr_server) builds its model at startup, which takes
# minutes on a cold start: a current image opens its port first and answers 503 "loading" (with
# Retry-After on its work routes) until it can serve; an older image keeps its port closed meanwhile,
# so a call is refused. A node's short transient retry (seconds) cannot outlast that, so a call that
# fails with one of those two "starting" signals waits here, polling /health until a 200 or the
# configured bound, then is made once more. A 503 "server overloaded" (a busy server: same status,
# same Retry-After) is NOT a start: only the loading gate's own body says "loading". One instance
# waits AT MOST ONCE: concurrent callers (the crops of an OCR node, the batches of an embedder) share
# that one wait, and once it has run (ready or given up) a later failure is never waited for again,
# so a server that never comes back costs the bound once per node run, not once per call. A server that answers "unhealthy" (failed build) or
# rejects the credentials fails at once: waiting cannot fix either. ``poll`` is the reusable core: the
# worker's preflight sweep uses it to wait out a node whose preflight reports "loading". It runs
# INSIDE a node's run() (or the sweep), reading config values only — no DB/S3, the pure invariant holds.

# ====== Standard Library Imports ======
import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

# ====== Third-Party Library Imports ======
import httpx
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.openai_compat import (
    EndpointReachability,
    EndpointStartingError,
    EndpointUnreachableError,
)

_Result = TypeVar("_Result")

# The poll interval when the server gives no Retry-After (its /health sends none; a refused
# connection says nothing). Short against a model build (minutes), long against a probe (ms).
_POLL_SECONDS = 5.0
# The shortest pause between two polls, whatever the server says: a "Retry-After: 0" must never turn
# the wait into back-to-back /health requests against a server busy building its model.
_MIN_POLL_SECONDS = 1.0
# The longest Retry-After honoured between two polls: a misbehaving header must never make one sleep
# swallow the whole bound.
_RETRY_AFTER_CAP_SECONDS = 30.0
# The error text of the 503 a model server's loading gate answers while its model builds
# (model_server_core's LOADING_MESSAGE, pinned by its own tests). It is what tells "still loading" from
# "server overloaded", whose 503 carries the same Retry-After.
LOADING_ERROR = "model is still loading — try again shortly"


class ModelServerUnavailableError(EndpointUnreachableError):
    """The model server was still not ready when the bounded wait ran out.

    An ``EndpointUnreachableError``, so every handler of an unreachable endpoint (the sweep, the
    graph's failure path) covers it. Its message names the node kind, the bound and the last state
    seen, never the endpoint or a provider's text.
    """


class ModelServerStartup:
    """The bounded wait for one model server endpoint, then one more call.

    Args:
        node_kind (str): The calling node's KIND, named in logs and errors.
        base_url (str): The model server's base URL (its /health is polled).
        api_key (str): Bearer token for the /health probe ("" when none).
        wait_seconds (float): The bound of one wait (the node's ``cold_start_wait_seconds``); 0
            disables the wait, the first error is then re-raised as is.
        probe_timeout_seconds (float): Per-attempt timeout of one /health probe.
    """

    logger = loggerplusplus.bind(identifier="ModelServerStartup")

    def __init__(
        self,
        *,
        node_kind: str,
        base_url: str,
        api_key: str,
        wait_seconds: float,
        probe_timeout_seconds: float,
    ) -> None:
        self._node_kind = node_kind
        self._base_url = base_url
        self._api_key = api_key
        self._wait_seconds = wait_seconds
        self._probe_timeout_seconds = probe_timeout_seconds
        # The one wait of this instance, shared by every caller (None until a call needs it).
        self._wait: asyncio.Future[None] | None = None

    # ------------------------------------------------------------------ signals
    @staticmethod
    def is_starting(error: Exception) -> bool:
        """Whether a call failed because its model server is still starting.

        Two signals: the connection was refused (an older image keeps its port closed while it
        loads), or the loading gate's 503 (a current image: ``Retry-After`` and the "loading" error
        text). Its 503 after a failed build has no ``Retry-After``, and a busy server's 503 "server
        overloaded" (paddle_server's lock wait, bge_server's full queue) says nothing of loading:
        neither is a start. A busy server is still computing an earlier request, so waiting for its
        /health and calling again would only queue the same work behind it.
        """
        if isinstance(error, httpx.ConnectError):
            return True
        return isinstance(error, httpx.HTTPStatusError) and ModelServerStartup.is_loading(
            error.response
        )

    @staticmethod
    def is_loading(response: httpx.Response) -> bool:
        """Whether a response is the loading gate's 503 (503, ``Retry-After``, the loading text)."""
        if response.status_code != 503 or "Retry-After" not in response.headers:
            return False
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError, httpx.ResponseNotRead):  # not the gate's JSON object
            return False
        return isinstance(detail, dict) and detail.get("error") == LOADING_ERROR

    @staticmethod
    def _retry_after(error: Exception) -> float | None:
        """The ``Retry-After`` delay a failed call or probe carried, else None."""
        if isinstance(error, EndpointStartingError):
            return error.retry_after_seconds
        if isinstance(error, httpx.HTTPStatusError):
            return EndpointReachability.retry_after_seconds(error.response)
        return None

    @staticmethod
    def _next_delay(error: Exception) -> float:
        """The sleep before the next poll: the server's Retry-After (within [1 s, 30 s]), else 5 s."""
        delay = ModelServerStartup._retry_after(error)
        if delay is None:
            return _POLL_SECONDS
        return max(min(delay, _RETRY_AFTER_CAP_SECONDS), _MIN_POLL_SECONDS)

    # ------------------------------------------------------------------ waits
    @classmethod
    async def poll(
        cls,
        probe: Callable[[], Awaitable[None]],
        *,
        node_kind: str,
        wait_seconds: float,
        tolerate_unreachable: bool,
        first_delay: float = 0.0,
        bound_label: str = "cold_start_wait_seconds",
    ) -> None:
        """
        Repeat ``probe`` while the server is starting, until it passes or ``wait_seconds`` run out.

        Args:
            probe (Callable[[], Awaitable[None]]): One readiness check; returns when the server
                can serve, raises ``EndpointStartingError`` while it loads.
            node_kind (str): The node's KIND, named in logs and in the timeout error.
            wait_seconds (float): The bound of the whole wait (from the first probe).
            tolerate_unreachable (bool): Also keep waiting on a refused/unanswered probe — True once
                a call was already refused (an older image starting), False for a preflight (a wrong
                URL must keep failing fast).
            first_delay (float): Sleep before the first probe (a Retry-After already received).
            bound_label (str): What set ``wait_seconds``, named in the timeout error.

        Raises:
            ModelServerUnavailableError: Still starting when the bound ran out.
            Exception: Any other probe failure (unhealthy, auth, ...) at once, unchanged.
        """
        # The bound is the wall clock of the wait, never less than the time slept: a frozen or coarse
        # clock can never make the wait endless.
        started = time.monotonic()
        slept = 0.0
        delay = min(first_delay, _RETRY_AFTER_CAP_SECONDS)
        state = ""  # empty until a probe sees the server starting (a ready server logs nothing)
        while True:
            # 1. Sleep the server's hint (never past the bound), then probe once.
            if delay > 0:
                elapsed = max(time.monotonic() - started, slept)
                pause = max(min(delay, wait_seconds - elapsed), 0.0)
                await asyncio.sleep(pause)
                slept += pause
            try:
                await probe()
            except EndpointStartingError as error:
                cls.__log_start(node_kind, wait_seconds, state)
                state, delay = "loading", cls._next_delay(error)
            except EndpointUnreachableError as error:
                # A not-ready server that is not loading (unhealthy) never recovers by itself.
                if not tolerate_unreachable or type(error) is not EndpointUnreachableError:
                    raise
                cls.__log_start(node_kind, wait_seconds, state)
                state, delay = "unreachable", _POLL_SECONDS
            else:
                if state:
                    cls.logger.info(f"END wait for model server (node={node_kind}, ready)")
                return
            # 2. Out of time: fail with the last state seen (the endpoint stays in the logs only).
            if max(time.monotonic() - started, slept) >= wait_seconds:
                raise ModelServerUnavailableError(
                    f"{node_kind}: model server unavailable — still {state} after "
                    f"{wait_seconds:g} s ({bound_label})"
                )
            cls.logger.debug(f"{node_kind}: model server still {state}; next poll in {delay:g}s")

    @classmethod
    def __log_start(cls, node_kind: str, wait_seconds: float, state: str) -> None:
        """Log the START of a wait once, on the first probe that finds the server not ready."""
        if not state:
            cls.logger.info(
                f"START wait for model server (node={node_kind}, bound={wait_seconds:g}s)"
            )

    async def wait_until_ready(self, trigger: Exception | None = None) -> None:
        """Poll the server's /health until it can serve, within ``wait_seconds``.

        Args:
            trigger (Exception | None): The failed call that started the wait; its Retry-After, if
                any, is honoured before the first poll.

        Raises:
            ModelServerUnavailableError: Still starting (loading or refused) when the bound ran out.
            EndpointNotReadyError: The server answered "unhealthy" (failed build).
            EndpointAuthError: The server rejected the credentials.
        """

        async def _probe() -> None:
            await EndpointReachability.check_ready(
                node_kind=self._node_kind,
                base_url=self._base_url,
                api_key=self._api_key,
                timeout_seconds=self._probe_timeout_seconds,
            )

        retry_after = self._retry_after(trigger) if trigger is not None else None
        await self.poll(
            _probe,
            node_kind=self._node_kind,
            wait_seconds=self._wait_seconds,
            tolerate_unreachable=True,
            first_delay=0.0 if retry_after is None else retry_after,
        )

    def should_wait(self, error: Exception) -> bool:
        """Whether this failed call should join the instance's one wait.

        Only a start, with a bound. Before or during the wait: yes (it is started or joined). After
        a wait that ended ready: yes, it returns at once and the call is made once more (no new
        wait). After a wait that gave up (or was cancelled): no, the call fails at once.
        """
        if self._wait_seconds <= 0 or not self.is_starting(error):
            return False
        if self._wait is None or not self._wait.done():
            return True
        return not self._wait.cancelled() and self._wait.exception() is None

    async def await_ready(self, trigger: Exception) -> None:
        """Join this instance's one wait, starting it on the first call (see ``should_wait``).

        Raises:
            The wait's own error (unavailable, unhealthy, auth), to every caller that joined it.
        """
        if self._wait is None:
            self.logger.warning(
                f"{self._node_kind}: model server is starting ({type(trigger).__name__}); waiting "
                f"up to {self._wait_seconds:g}s for it"
            )
            self._wait = asyncio.ensure_future(self.wait_until_ready(trigger))
        await self._wait

    async def run(self, operation: Callable[[], Awaitable[_Result]]) -> _Result:
        """
        Run a call; if its model server is starting, wait for it (bounded), then call once more.

        Args:
            operation (Callable[[], Awaitable]): The zero-arg call (with its own transient retry).

        Returns:
            The call's result.

        Raises:
            Exception: A non-start failure unchanged; the wait's error when the server never became
                ready; or the second call's own error.
        """
        try:
            return await operation()
        except Exception as error:  # noqa: BLE001 — re-raised below unless the server is starting
            if not self.should_wait(error):
                raise
            await self.await_ready(error)
        return await operation()


__all__ = ["LOADING_ERROR", "ModelServerStartup", "ModelServerUnavailableError"]
