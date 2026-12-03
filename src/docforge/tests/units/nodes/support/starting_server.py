# ====== Code Summary ======
# StartingServer — a scripted model server for the startup-wait tests, with no network and no real
# sleep. It answers through httpx.MockTransport on a simulated clock that advances only by the
# (recorded) asyncio.sleep calls: before ``ready_after`` simulated seconds it refuses, answers 503
# "loading" (work routes with Retry-After), 503 "unhealthy" or 401; from then on it serves (/health 200,
# an empty parse page, embeddings, an OCR reading). It records every request and every sleep.

# ====== Standard Library Imports ======
import asyncio
import json

# ====== Third-Party Library Imports ======
import httpx
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.model_server import LOADING_ERROR

_REAL_ASYNC_CLIENT = httpx.AsyncClient
# More requests than any bounded wait makes: a runaway retry loop fails the test instead of hanging it.
_RUNAWAY_REQUESTS = 2000


class StartingServer:
    """A model server that can serve once ``ready_after`` simulated seconds have passed.

    Before that, ``mode`` sets its work routes and ``health`` its /health (default: same as mode):
    "refuse" (an older image, port closed), "loading" (a current image: /health 503 "loading", work
    routes the loading gate's 503 + Retry-After), "busy" (work routes 503 "server overloaded" +
    Retry-After), "unhealthy" (failed build: /health 503 "unhealthy", work routes 503 without
    Retry-After) or "auth" (401 everywhere); ``health="ready"`` answers /health 200 at once (a server
    that is up but whose work routes stay busy).
    """

    def __init__(
        self, mode: str, ready_after: float, *, health: str | None = None, retry_after: str = "10"
    ) -> None:
        self.mode, self.health, self.retry_after = mode, health or mode, retry_after
        self.ready_after = ready_after
        self.now = 0.0
        self.sleeps: list[float] = []
        self.requests: list[tuple[str, str]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "StartingServer":
        """Route every httpx.AsyncClient of the test to this server and record asyncio.sleep."""
        transport = httpx.MockTransport(self.__answer)
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda *a, **k: _REAL_ASYNC_CLIENT(*a, **{**k, "transport": transport}),
        )

        async def _sleep(delay: float, *args: object, **kwargs: object) -> None:
            self.sleeps.append(delay)
            self.now += delay

        monkeypatch.setattr(asyncio, "sleep", _sleep)
        return self

    def count(self, method: str, path: str) -> int:
        """How many requests of this method reached this path."""
        return self.requests.count((method, path))

    def __answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if len(self.requests) > _RUNAWAY_REQUESTS:
            raise AssertionError(f"runaway: more than {_RUNAWAY_REQUESTS} requests")
        is_health = request.url.path == "/health"
        if self.now >= self.ready_after:
            return httpx.Response(200, json={"status": "ok"} if is_health else self.__work(request))
        state = self.health if is_health else self.mode
        if is_health and state == "ready":
            return httpx.Response(200, json={"status": "ok"})
        if state == "refuse":
            raise httpx.ConnectError("refused", request=request)
        if state == "auth":
            return httpx.Response(401)
        if is_health:
            return httpx.Response(503, json={"status": state, "detail": "http://internal/x"})
        if state == "loading":  # the loading gate's own answer
            return httpx.Response(
                503,
                json={"detail": {"error": LOADING_ERROR}},
                headers={"Retry-After": self.retry_after},
            )
        if state == "busy":  # a full queue or a held model lock: same status, same Retry-After
            return httpx.Response(
                503,
                json={"detail": {"error": "server overloaded — try again shortly"}},
                headers={"Retry-After": self.retry_after},
            )
        return httpx.Response(503, json={"detail": {"error": "model failed to load"}})

    @staticmethod
    def __work(request: httpx.Request) -> object:
        if request.url.path == "/ocr":
            return {"text": "read", "confidence": 0.9}
        if not request.url.path.startswith("/embed"):
            return {"pages": []}
        inputs = json.loads(request.content)["inputs"]
        dense = [[0.1] * 4 for _ in inputs]
        sparse = [[{"index": 3, "value": 0.7}] for _ in inputs]
        if request.url.path == "/embed":
            return dense
        if request.url.path == "/embed_sparse":
            return sparse
        return {"dense": dense, "sparse": sparse}


__all__ = ["StartingServer"]
