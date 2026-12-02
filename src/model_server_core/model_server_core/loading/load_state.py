# ====== Code Summary ======
# LoadState: the closed set of phases of a server's background model build, as GET /health reports
# them and as the loading gate reads them.

# ====== Standard Library Imports ======
from __future__ import annotations

from enum import Enum


class LoadState(str, Enum):
    """Phase of the background model build of a server.

    NOT_STARTED is the state of an app whose lifespan never ran (a test client without it); the
    lifespan moves it to LOADING before the port serves its first request.
    """

    NOT_STARTED = "not_started"
    LOADING = "loading"
    LOADED = "loaded"
    FAILED = "failed"
