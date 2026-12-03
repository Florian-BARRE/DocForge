# ====== Code Summary ======
# Test doubles for the refusal paths of the direct-HTTP nodes (sidecar parsers, gotenberg):
#   - ``HttpFailure`` names one way a provider refuses a call: an httpx transport exception raised by
#     ``post``, or an HTTP status answered (whose ``raise_for_status`` raises the real HTTPStatusError).
#   - ``FailingProvider.install`` routes every httpx.AsyncClient of the test to a stand-in whose ``post``
#     always fails that way, counts the posts, and empties the process-wide HttpClientPool (a client
#     cached by another test must never answer instead). Its ``get`` (a /health probe) fails the same
#     way: a provider down for its work route is down for its health route too.
#   - ``SleepRecorder.install`` replaces ``asyncio.sleep`` so a retry loop's pauses are recorded
#     instead of waited.
# Test support only: no production file is touched.

# ====== Standard Library Imports ======
import asyncio
from collections.abc import Callable
from dataclasses import dataclass

# ====== Third-Party Library Imports ======
import httpx
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.http_pool import HttpClientPool


@dataclass(frozen=True)
class HttpFailure:
    """One refusal: ``raises`` builds the exception ``post`` raises, else ``status`` is answered."""

    name: str
    raises: Callable[[httpx.Request], Exception] | None = None
    status: int | None = None


HTTP_FAILURES = [
    HttpFailure("connect_refused", raises=lambda r: httpx.ConnectError("refused", request=r)),
    HttpFailure("connect_timeout", raises=lambda r: httpx.ConnectTimeout("slow", request=r)),
    HttpFailure("read_timeout", raises=lambda r: httpx.ReadTimeout("slow", request=r)),
    HttpFailure(
        "remote_protocol_error",
        raises=lambda r: httpx.RemoteProtocolError("closed", request=r),
    ),
    HttpFailure("status_400", status=400),
    HttpFailure("status_401", status=401),
    HttpFailure("status_413", status=413),
    HttpFailure("status_429", status=429),
    HttpFailure("status_500", status=500),
    HttpFailure("status_503", status=503),
]


class FailingProvider:
    """Answers every ``post`` with the same failure and counts the attempts."""

    def __init__(self, failure: HttpFailure) -> None:
        self._failure = failure
        self.posts = 0
        self.clients_built = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Route every httpx.AsyncClient of the test to this provider, behind an empty pool."""
        provider = self

        class _Client:
            def __init__(self, *args: object, **kwargs: object) -> None:
                provider.clients_built += 1
                self.is_closed = False

            async def __aenter__(self) -> "_Client":
                return self

            async def __aexit__(self, *exc: object) -> None:
                return None

            async def aclose(self) -> None:
                self.is_closed = True

            async def get(self, url: str, **kwargs: object) -> httpx.Response:
                request = httpx.Request("GET", f"http://provider.invalid{url}")
                if provider._failure.raises is not None:
                    raise provider._failure.raises(request)
                return httpx.Response(provider._failure.status or 500, request=request)

            async def post(self, url: str, **kwargs: object) -> httpx.Response:
                provider.posts += 1
                request = httpx.Request("POST", f"http://provider.invalid{url}")
                if provider._failure.raises is not None:
                    raise provider._failure.raises(request)
                return httpx.Response(provider._failure.status or 500, request=request)

        monkeypatch.setattr(httpx, "AsyncClient", _Client)
        monkeypatch.setattr(HttpClientPool, "_clients", {})


class SleepRecorder:
    """Records the pauses of a retry loop instead of waiting them."""

    def __init__(self) -> None:
        self.pauses: list[float] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Replace ``asyncio.sleep`` for the test (every retry loop reads it from ``asyncio``)."""
        recorder = self

        async def _sleep(delay: float, *args: object, **kwargs: object) -> None:
            recorder.pauses.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _sleep)
