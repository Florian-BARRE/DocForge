# ====== Code Summary ======
# ProcessExit: what a model server does once its background model build has failed: stop the process
# with a non-zero code, so the container's restart policy retries the build. Docker restarts a
# container that exits, never one that is merely unhealthy, so a server that stayed up after a failed
# download would stay down until someone restarted it by hand. The logs are flushed first: the cause
# of the failure must survive the exit.

# ====== Standard Library Imports ======
from __future__ import annotations

import os
import sys
from typing import Final

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass, loggerplusplus

# ====== Constants ======
BUILD_FAILED_EXIT_CODE: Final[int] = 1


class ProcessExit(LoggerClass):
    """Stops the whole process at once with a non-zero exit code.

    `os._exit` rather than `sys.exit`: the failure is seen on the event loop inside uvicorn, which would
    swallow a `SystemExit` and end with code 0. Nothing is lost by skipping the graceful shutdown: no
    work route has served anything (the loading gate held them), and the half-built model dies with
    the process.

    Args:
        exit_code (int): The code the process exits with.
    """

    # Private attributes
    _exit_code: int

    def __init__(self, exit_code: int = BUILD_FAILED_EXIT_CODE) -> None:
        LoggerClass.__init__(self)
        self._exit_code = exit_code

    def __call__(self) -> None:
        """Flush the logs, then end the process with the exit code."""
        self.logger.error(
            f"Exiting with code {self._exit_code} after the failed model build, so the restart "
            f"policy retries it"
        )
        loggerplusplus.complete()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(self._exit_code)
