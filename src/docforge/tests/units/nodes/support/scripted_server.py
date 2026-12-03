# ====== Code Summary ======
# ScriptedServer — a model server whose work route answers from a script, one entry per request, for
# the resend tests of ModelServerCall. No network and no real sleep: it answers through
# httpx.MockTransport on a simulated clock that advances only by the (recorded) asyncio.sleep calls.
# Each entry is one way a request ends: refused before connecting, the loading gate's 503, the process
# killed while it computes, a read timeout, a busy server's 503, a 500, or a result. It records which
# requests reached the server's work: the count the resend bound is about.

# ====== Standard Library Imports ======
import asyncio

# ====== Third-Party Library Imports ======
import httpx
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.model_server import LOADING_ERROR

_REAL_ASYNC_CLIENT = httpx.AsyncClient
# More requests than any bounded call makes: a runaway resend loop fails the test instead of hanging.
_RUNAWAY_REQUESTS = 500

# The outcomes of a request, in the order a script names them.
OUTCOMES = ("refuse", "loading", "kill", "timeout", "busy", "fail", "ok")
# The outcomes of a request that reached the server's work (it computed, or may still compute, it).
REACHED_WORK = frozenset({"kill", "timeout", "busy", "fail", "ok"})


class ScriptedServer:
    """A model server answering its N-th work request with ``script[N]`` (the last entry repeats).

    /health answers 503 "loading" before ``ready_after`` simulated seconds and 200 from then on.
    """

    def __init__(self, script: list[str], *, ready_after: float = 0.0) -> None:
        self.script = script
        self.ready_after = ready_after
        self.now = 0.0
        self.sleeps: list[float] = []
        self.work: list[str] = []  # the outcome of each work request, in order
        self.health_probes = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "ScriptedServer":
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

    @property
    def computed(self) -> int:
        """How many work requests reached the server's work."""
        return sum(outcome in REACHED_WORK for outcome in self.work)

    def __answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            self.health_probes += 1
            if self.now >= self.ready_after:
                return httpx.Response(200, json={"status": "ok"})
            return httpx.Response(503, json={"status": "loading"}, headers={"Retry-After": "10"})
        outcome = self.script[min(len(self.work), len(self.script) - 1)]
        self.work.append(outcome)
        if len(self.work) > _RUNAWAY_REQUESTS:
            raise AssertionError(f"runaway: more than {_RUNAWAY_REQUESTS} requests")
        return self.__outcome(outcome, request)

    @staticmethod
    def __outcome(outcome: str, request: httpx.Request) -> httpx.Response:
        if outcome == "refuse":
            raise httpx.ConnectError("refused", request=request)
        if outcome == "kill":
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        if outcome == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if outcome == "loading":
            body = {"detail": {"error": LOADING_ERROR}}
            return httpx.Response(503, json=body, headers={"Retry-After": "10"})
        if outcome == "busy":
            body = {"detail": {"error": "server overloaded — try again shortly"}}
            return httpx.Response(503, json=body, headers={"Retry-After": "10"})
        if outcome == "fail":
            return httpx.Response(500, json={"detail": {"error": "internal error"}})
        if request.url.path == "/ocr":
            return httpx.Response(200, json={"text": "read", "confidence": 0.9})
        return httpx.Response(200, json={"pages": []})


__all__ = ["OUTCOMES", "REACHED_WORK", "ScriptedServer"]
