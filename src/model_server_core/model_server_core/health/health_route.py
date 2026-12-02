# ====== Code Summary ======
# HealthRoute: GET /health, the liveness + readiness probe shared by every model host. It answers from
# the moment the port opens: HTTP 503 while the model builds in the background (status="loading"),
# when the build failed or the host can never serve (status="unhealthy"), so compose healthchecks and
# the DocForge worker's preflight never hit an unready container; 200 once ready. The body details the
# build (its phase, each part's state). Logged at DEBUG only: health is polled at high frequency.

# ====== Standard Library Imports ======
from __future__ import annotations

from typing import Final

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Response
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from model_server_core.loading import LoadState

# ====== Local Project Imports ======
from .health_models import HealthResponse, HealthStatus
from .health_source import HealthSource

# ====== Constants ======
HEALTH_PATH: Final[str] = "/health"
LOADING_DETAIL: Final[str] = "Model is still loading."
LOAD_FAILED_DETAIL: Final[str] = "Model failed to load; the cause is in the server logs."


class HealthRoute(LoggerClass):
    """Builds the router that serves GET /health.

    Args:
        source (HealthSource): Where readiness, blockers and the device come from.
        response_model (type[HealthResponse]): Documented body model (a subclass when the server
            reports more fields).
    """

    # Public attributes
    router: APIRouter

    # Private attributes
    _source: HealthSource

    def __init__(
        self, source: HealthSource, response_model: type[HealthResponse] = HealthResponse
    ) -> None:
        LoggerClass.__init__(self)
        self._source = source
        self.router = APIRouter()
        self.router.add_api_route(
            HEALTH_PATH, self.handle, methods=["GET"], response_model=response_model
        )

    # =======================
    #   Public Methods
    # =======================
    async def handle(self, response: Response) -> HealthResponse:
        """Liveness + readiness probe.

        Args:
            response (Response): FastAPI response object used to set the HTTP status code.

        Returns:
            HealthResponse: 200 "ok" when ready; 503 "unhealthy" (blocker, failed build) or
                "loading" otherwise.
        """
        self.logger.debug("GET /health")

        # 1. Hard gate: a host that can never serve is reported up front, before readiness, so the
        #    container never advertises a readiness it cannot honour.
        blocker = self._source.health_blocker()
        if blocker is not None:
            response.status_code = 503
            return self._source.build_health(HealthStatus.UNHEALTHY, False, blocker)

        # 2. A failed build will not recover by waiting: unhealthy, the cause stays in the logs.
        if self._source.load_state() is LoadState.FAILED:
            response.status_code = 503
            return self._source.build_health(HealthStatus.UNHEALTHY, False, LOAD_FAILED_DETAIL)

        # 3. Readiness: the model service must be built before any request is served.
        if not self._source.is_ready():
            response.status_code = 503
            return self._source.build_health(HealthStatus.LOADING, False, LOADING_DETAIL)

        return self._source.build_health(HealthStatus.OK, True, None)
