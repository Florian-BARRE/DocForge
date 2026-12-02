# ====== Code Summary ======
# ModelLoader: runs a server's blocking model build on a daemon thread, then its async completion hook
# on the event loop, so uvicorn opens its port at once and GET /health answers during the whole build
# (a model that takes minutes to download no longer makes callers see a refused connection). It keeps
# the phase (loading, loaded, failed) and the build's duration for GET /health and the loading gate.
# A failed build is logged with its cause (the logs only), then handed to `on_failed`, by default a
# process exit with a non-zero code so the container's restart policy retries the build.

# ====== Standard Library Imports ======
from __future__ import annotations

import asyncio
import contextlib
import threading
import time
import traceback
from collections.abc import Awaitable, Callable

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Local Project Imports ======
from .load_state import LoadState
from .process_exit import ProcessExit


class ModelLoader(LoggerClass):
    """The background build of one server's model, and its observable phase.

    The build runs on a DAEMON thread, not on the default executor: an executor thread is joined at
    interpreter exit, so a container stopped in the middle of a download would wait for the whole
    download before exiting.

    Args:
        name (str): Name used in the logs (the server's title).
        on_failed (Callable[[], None] | None): Called once a build failed and was logged; a
            `ProcessExit` by default. Public so a test can replace it before the lifespan runs.
    """

    # Public attributes
    on_failed: Callable[[], None]

    # Private attributes
    _name: str
    _state: LoadState
    _started_at: float | None
    _finished_at: float | None
    _task: asyncio.Task[None] | None
    _settled: threading.Event

    def __init__(self, name: str, on_failed: Callable[[], None] | None = None) -> None:
        LoggerClass.__init__(self)
        self.on_failed = on_failed or ProcessExit()
        self._name = name
        self._state = LoadState.NOT_STARTED
        self._started_at = None
        self._finished_at = None
        self._task = None
        self._settled = threading.Event()

    # =======================
    #   Properties
    # =======================
    @property
    def state(self) -> LoadState:
        """The current phase of the build."""
        return self._state

    @property
    def elapsed_seconds(self) -> float | None:
        """Seconds spent building so far, or the total once settled; None before the start."""
        if self._started_at is None:
            return None
        end = self._finished_at if self._finished_at is not None else time.monotonic()
        return round(end - self._started_at, 1)

    # =======================
    #   Private Methods
    # =======================
    async def _build_off_the_loop(self, build: Callable[[], None]) -> None:
        """Run `build` on a daemon thread and await its outcome without blocking the loop."""
        loop = asyncio.get_running_loop()
        outcome: asyncio.Future[None] = loop.create_future()

        def settle(error: BaseException | None) -> None:
            # Runs on the loop; the future may already be cancelled by a shutdown.
            if outcome.done():
                return
            if error is None:
                outcome.set_result(None)
            else:
                outcome.set_exception(error)

        def work() -> None:
            error: BaseException | None = None
            try:
                build()
            except BaseException as exc:  # noqa: BLE001 — handed to the awaiting task as is
                error = exc
            # The loop is gone when the app stopped during the build: nobody waits any more.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(settle, error)

        threading.Thread(target=work, name=f"model-build:{self._name}", daemon=True).start()
        await outcome

    async def _run(
        self, build: Callable[[], None], on_built: Callable[[], Awaitable[None]]
    ) -> None:
        """Build, then complete; record the outcome. A failure is logged, then `on_failed`."""
        try:
            # 1. The blocking build (download + weights), off the event loop.
            await self._build_off_the_loop(build)

            # 2. The server's async completion (engines, warmup), on the serving loop.
            await on_built()
        except asyncio.CancelledError:
            self.logger.info(f"Model build of {self._name} abandoned (the server is stopping)")
            raise
        except Exception as exc:
            self._record(LoadState.FAILED)
            trace = "".join(traceback.format_exception(exc))
            self.logger.error(
                f"END model build of {self._name}: FAILED after {self.elapsed_seconds}s\n{trace}"
            )
            # The waiters are released only once `on_failed` ran (a process exit, or a test's
            # recorder that must be visible by the time `wait` returns).
            self.on_failed()
            self._settled.set()
        else:
            self._record(LoadState.LOADED)
            self.logger.info(
                f"END model build of {self._name}: loaded in {self.elapsed_seconds}s, ready"
            )
            self._settled.set()

    def _record(self, state: LoadState) -> None:
        """Record a final phase and its time."""
        self._finished_at = time.monotonic()
        self._state = state

    # =======================
    #   Public Methods
    # =======================
    def start(self, build: Callable[[], None], on_built: Callable[[], Awaitable[None]]) -> None:
        """Start the build in the background; must be called on the serving event loop.

        Args:
            build (Callable[[], None]): The blocking build (run on a daemon thread).
            on_built (Callable[[], Awaitable[None]]): The async completion, awaited after `build`.

        Raises:
            RuntimeError: If the build was already started, or no event loop is running.
        """
        if self._state is not LoadState.NOT_STARTED:
            raise RuntimeError(f"The model build of {self._name} was already started.")
        self.logger.info(f"START model build of {self._name} (in the background, port open)")
        self._started_at = time.monotonic()
        self._state = LoadState.LOADING
        self._task = asyncio.get_running_loop().create_task(self._run(build, on_built))

    async def stop(self) -> None:
        """Abandon a build still running (shutdown); a no-op once it settled.

        The daemon thread cannot be interrupted: it ends with the process.
        """
        if self._task is None or self._task.done():
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task

    def wait(self, timeout: float) -> bool:
        """Block the calling thread until the build settles (tests, tools).

        Args:
            timeout (float): Seconds to wait at most.

        Returns:
            bool: True when the build settled (loaded or failed) within `timeout`.
        """
        return self._settled.wait(timeout)
