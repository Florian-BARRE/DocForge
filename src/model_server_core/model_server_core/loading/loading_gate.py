# ====== Code Summary ======
# LoadingGate: the ASGI middleware that keeps a server's work routes closed while its model builds in
# the background. A request to a work route gets a 503 with Retry-After during the build, and a 503
# without it once the build failed (retrying will not help until the server restarts). GET /health and
# the OpenAPI pages stay open, so the build can be watched. The body has the shape of the servers'
# other 503s and never carries the cause of a failure.

# ====== Standard Library Imports ======
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from typing import Any, Final

# ====== Third-Party Library Imports ======
from fastapi.responses import JSONResponse
from loggerplusplus import LoggerClass

# ====== Local Project Imports ======
from .load_state import LoadState
from .model_loader import ModelLoader

# ====== Type Hints ======
# The ASGI interface, spelled out so the core depends on FastAPI only (not on Starlette directly).
type Scope = MutableMapping[str, Any]
type Message = MutableMapping[str, Any]
type Receive = Callable[[], Awaitable[Message]]
type Send = Callable[[Message], Awaitable[None]]
type ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# ====== Constants ======
LOADING_MESSAGE: Final[str] = "model is still loading — try again shortly"
LOAD_FAILED_MESSAGE: Final[str] = "model failed to load — the server needs a restart"


class LoadingGate(LoggerClass):
    """ASGI middleware: 503 on the work routes until the model build has succeeded.

    Args:
        app (ASGIApp): The wrapped application.
        loader (ModelLoader): The build whose phase opens or closes the gate.
        open_paths (Iterable[str]): Paths served whatever the phase (health, OpenAPI pages).
        retry_after_seconds (int): Value of the Retry-After header during the build.
    """

    # Private attributes
    _app: ASGIApp
    _loader: ModelLoader
    _open_paths: frozenset[str]
    _retry_after: str

    def __init__(
        self,
        app: ASGIApp,
        *,
        loader: ModelLoader,
        open_paths: Iterable[str],
        retry_after_seconds: int,
    ) -> None:
        LoggerClass.__init__(self)
        self._app = app
        self._loader = loader
        self._open_paths = frozenset(open_paths)
        self._retry_after = str(retry_after_seconds)

    def _refusal(self, path: str) -> JSONResponse | None:
        """The 503 for a request to `path` in the current phase, or None to let it through."""
        if path in self._open_paths:
            return None
        state = self._loader.state
        if state is LoadState.LOADING:
            self.logger.debug(f"Refused {path}: model still loading")
            return JSONResponse(
                status_code=503,
                content={"detail": {"error": LOADING_MESSAGE}},
                headers={"Retry-After": self._retry_after},
            )
        if state is LoadState.FAILED:
            self.logger.debug(f"Refused {path}: model build failed")
            return JSONResponse(status_code=503, content={"detail": {"error": LOAD_FAILED_MESSAGE}})
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer the 503 itself, or hand the request to the app."""
        if scope["type"] == "http":
            refusal = self._refusal(scope["path"])
            if refusal is not None:
                await refusal(scope, receive, send)
                return
        await self._app(scope, receive, send)
