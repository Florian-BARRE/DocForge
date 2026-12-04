# ====== Code Summary ======
# ShieldedTerminalWrite — drive a job's terminal write to completion while the task running it is being
# hard-cancelled (arq's outer job_timeout, a worker SIGTERM, a hot-reload). The one owner of that
# mechanism: the ingest failure handler, the rebuild_index task and the metadata_sync task all call it
# from their ``except asyncio.CancelledError`` branch, then re-raise the cancellation. Best-effort by
# contract: a write error is logged, never raised (the startup reclaim and the reaper are the backstops
# for a hard kill that skips this path entirely). ``complete`` is the same mechanism for a write whose
# result the caller needs (the park of a suspended job): it returns the result or raises the write's
# error, and re-raises a cancellation that arrived meanwhile only once the write has committed.

# ====== Standard Library Imports ======
import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

_T = TypeVar("_T")


class ShieldedTerminalWrite:
    """Complete one terminal write under cancellation: shielded, re-awaited, never raised."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ShieldedTerminalWrite is a static-only class and cannot be instantiated.")

    @staticmethod
    async def drive(write: Callable[[], Awaitable[None]], logger: Any, label: str) -> None:
        """
        Run ``write`` to completion even through repeated cancellations of the caller.

        A hard cancel tears the task down with ``asyncio.CancelledError`` (a BaseException, so an
        ``except Exception`` misses it). The terminal write must still commit, or the job row stays
        RUNNING and keeps its locks. ``asyncio.shield`` stops the FIRST cancellation from killing the
        write, but a SECOND cancellation raised while awaiting the shield abandons the await and leaves
        the write unobserved: the same shielded task is therefore re-awaited until it is truly done.

        Args:
            write (Callable[[], Awaitable[None]]): The terminal write, as one unit (every row it must
                close, so a second cancel can never land between two of them).
            logger (Any): The caller's logger (the write failure is reported as a warning).
            label (str): What is being closed, for the log line (``"rebuild job <id>"``).
        """
        # 1. Start the write once, as its own task, so cancelling our wait never cancels it.
        task = asyncio.ensure_future(write())
        # 2. Re-await the shielded task until it is done, absorbing repeated cancellations of our wait.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                # Only stop if the write itself was cancelled (it is shielded, so it cannot in practice).
                if task.cancelled():  # pragma: no cover - the write is shielded, never cancelled
                    return
                continue
            except Exception:
                # The write raised; the task is done — reported below.
                break
        # 3. Report a genuine write failure, never raise it: the reaper is the backstop.
        if not task.cancelled() and task.exception() is not None:
            logger.warning(
                f"Terminal write for {label} failed during a hard cancel "
                f"(the reaper is the backstop): {task.exception()}"
            )

    @staticmethod
    async def complete(write: Callable[[], Awaitable[_T]]) -> _T:
        """
        Run ``write`` to completion even if the caller is cancelled meanwhile, then return its result.

        Args:
            write (Callable[[], Awaitable[_T]]): The write, as one unit.

        Returns:
            _T: What the write returned.

        Raises:
            asyncio.CancelledError: The caller was cancelled during the write (raised after it).
            Exception: Whatever the write raised.
        """
        task: asyncio.Future[_T] = asyncio.ensure_future(write())
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                break
        result = task.result()
        if cancelled:
            raise asyncio.CancelledError
        return result


__all__ = ["ShieldedTerminalWrite"]
