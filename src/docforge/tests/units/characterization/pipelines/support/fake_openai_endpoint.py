# ====== Code Summary ======
# A stand-in for an OpenAI-compatible endpoint seen through the openai SDK, for the refusal paths of the
# chat nodes. ``install`` replaces the SDK's single network seam (``AsyncAPIClient._send_request``) so
# the SDK's OWN retry loop, Retry-After parsing and error mapping run for real, while every request
# reaching "the wire" is counted and answered by the scenario (an HTTP status with headers and a JSON
# body, or an httpx2 transport exception). It also pins the SDK's jitter to none (``random() == 0``)
# and records ``anyio.sleep`` instead of waiting, so the pause schedule is exact and costs no time.
# The LangChain client pool is emptied so a client cached by another test never answers.
# Test support only: no production file is touched.

# ====== Standard Library Imports ======
from collections.abc import Callable
from dataclasses import dataclass, field

# ====== Third-Party Library Imports ======
import anyio
import httpx2
import openai._base_client as openai_base_client
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.openai_compat.client_pool import LangChainClientPool


@dataclass(frozen=True)
class EndpointRefusal:
    """One way the endpoint refuses: an exception from the transport, else a status answered."""

    name: str
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    raises: Callable[[httpx2.Request], Exception] | None = None


_ERROR_BODY = {"error": {"message": "refused by the characterization endpoint", "type": "test"}}


class FakeOpenAIEndpoint:
    """Counts the SDK's requests, answers each with the refusal, records the SDK's pauses."""

    def __init__(self, refusal: EndpointRefusal) -> None:
        self._refusal = refusal
        self.sends = 0
        self.pauses: list[float] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Patch the SDK's transport seam, its jitter and its sleep for the test."""
        endpoint = self

        async def _send_request(
            client: object, request: httpx2.Request, **kwargs: object
        ) -> httpx2.Response:
            endpoint.sends += 1
            if endpoint._refusal.raises is not None:
                raise endpoint._refusal.raises(request)
            return httpx2.Response(
                endpoint._refusal.status or 500,
                request=request,
                headers=endpoint._refusal.headers,
                json=_ERROR_BODY,
            )

        async def _sleep(delay: float, *args: object, **kwargs: object) -> None:
            endpoint.pauses.append(round(delay, 6))

        monkeypatch.setattr(openai_base_client.AsyncAPIClient, "_send_request", _send_request)
        monkeypatch.setattr(openai_base_client, "random", lambda: 0.0)
        monkeypatch.setattr(anyio, "sleep", _sleep)
        monkeypatch.setattr(LangChainClientPool, "_chat_clients", {})
        monkeypatch.setattr(LangChainClientPool, "_embed_clients", {})
