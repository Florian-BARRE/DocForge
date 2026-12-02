# ====== Code Summary ======
# HealthSource: the port through which the /health route asks the server what it needs. `ModelServer`
# implements it structurally; the route depends on this contract, not on the server class, so the two
# stay in one direction (server -> health).

# ====== Standard Library Imports ======
from __future__ import annotations

from typing import Protocol

# ====== Internal Project Imports ======
from model_server_core.loading import LoadState

# ====== Local Project Imports ======
from .health_models import HealthResponse, HealthStatus


class HealthSource(Protocol):
    """What the /health route reads from the server."""

    def is_ready(self) -> bool:
        """Whether the model service is built and can serve requests."""
        ...

    def load_state(self) -> LoadState:
        """The phase of the background model build (a failed build is reported as unhealthy)."""
        ...

    def health_blocker(self) -> str | None:
        """A reason the host can NEVER serve (checked before readiness), or None when it can."""
        ...

    def current_device(self) -> str:
        """The compute device string reported in the body ("cuda" or "cpu")."""
        ...

    def build_health(self, status: HealthStatus, ready: bool, detail: str | None) -> HealthResponse:
        """Build the response body (a server may return a richer subclass)."""
        ...
