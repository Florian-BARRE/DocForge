# ====== Code Summary ======
# ModelServer: the abstract facade every DocForge model-host micro-service (bge, paddle, mineru,
# dots_ocr, and any future one) subclasses. It builds the FastAPI app and wires what the four servers
# used to duplicate: the lifespan (config validation, then the model build IN THE BACKGROUND so the
# port opens at once, shutdown hooks), the loading gate (503 + Retry-After on the work routes during
# the build), the detailed GET /health, the typed error handler, gzip, and the request guards (body
# cap, input validator). A server provides only what is its own: its title, its model service, its
# routes, and optional hooks.

# ====== Standard Library Imports ======
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import ClassVar, Generic, TypeVar

# ====== Third-Party Library Imports ======
from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from model_server_core.config import ServerConfig
from model_server_core.device import DeviceProbe
from model_server_core.errors import ServerErrorHandler
from model_server_core.guards import InputValidator, RequestBodyGuard
from model_server_core.health import (
    HEALTH_PATH,
    ComponentReport,
    HealthResponse,
    HealthRoute,
    HealthStatus,
    LoadHealth,
)
from model_server_core.loading import LoadingGate, LoadState, ModelLoader
from model_server_core.service import ModelComponent, ModelService

# ====== Type Hints ======
ConfigT = TypeVar("ConfigT", bound=ServerConfig)


class ModelServer(ABC, LoggerClass, Generic[ConfigT]):
    """Abstract model-host server: subclass it, provide the three abstract members, done.

    Adding a server = a `ServerConfig` subclass + a `ModelServer` subclass + its routes. The base
    wires the app in this order: lifespan, gzip, loading gate, error handler, GET /health, then
    `build_routes`.

    Startup validates the config (an invalid one aborts at once), then hands `startup()` (the model
    build) to a `ModelLoader` and lets uvicorn open the port: GET /health reports the build as it goes
    and the work routes answer 503 + Retry-After until it succeeded. A failed build is logged with
    its cause, then the process exits with a non-zero code (`on_build_failed`) so the container's
    restart policy retries it.

    Args:
        config (type[ConfigT]): The injected configuration (read once, never re-read here).
        device_probe (DeviceProbe | None): Device probe; the torch-free driver probe by default. A
            server that decides on torch/paddle injects a probe holding its own detector.
        error_handler (ServerErrorHandler | None): Exception-to-answer mapping; the default typed
            500 + correlation id handler by default.
        input_validator (InputValidator | None): Body decoders; image + PDF by default.
        on_build_failed (Callable[[], None] | None): What follows a failed model build; a
            `ProcessExit` (non-zero exit) by default. Tests inject a recorder.

    Raises:
        ValueError: If `config.MAX_BODY_BYTES` is not positive.
    """

    # Public attributes
    config: type[ConfigT]
    device_probe: DeviceProbe
    error_handler: ServerErrorHandler
    body_guard: RequestBodyGuard
    input_validator: InputValidator
    loader: ModelLoader
    health_response_model: ClassVar[type[HealthResponse]] = HealthResponse
    # Retry-After (seconds) of the 503 a work route answers while the model builds.
    loading_retry_after_seconds: ClassVar[int] = 10

    def __init__(
        self,
        config: type[ConfigT],
        *,
        device_probe: DeviceProbe | None = None,
        error_handler: ServerErrorHandler | None = None,
        input_validator: InputValidator | None = None,
        on_build_failed: Callable[[], None] | None = None,
    ) -> None:
        LoggerClass.__init__(self)
        self.config = config
        self.device_probe = device_probe or DeviceProbe()
        self.error_handler = error_handler or ServerErrorHandler()
        self.body_guard = RequestBodyGuard(max_bytes=config.MAX_BODY_BYTES)
        self.input_validator = input_validator or InputValidator.from_config(config)
        self.loader = ModelLoader(self.title, on_failed=on_build_failed)

    # =======================
    #   Abstract contract
    # =======================
    @property
    @abstractmethod
    def title(self) -> str:
        """Title of the FastAPI app and name used in the startup / shutdown logs."""

    @abstractmethod
    def model_service(self) -> ModelService:
        """The hosted model (or an aggregate of pipelines); its readiness drives GET /health."""

    @abstractmethod
    def build_routes(self, app: FastAPI) -> None:
        """Register the server's own routers (`app.include_router(...)`) on `app`.

        Called after the shared wiring, so a route may use `self.body_guard`,
        `self.input_validator` and `self.model_service()`.

        Args:
            app (FastAPI): The application being assembled.
        """

    # =======================
    #   Hooks (optional)
    # =======================
    @property
    def version(self) -> str:
        """Version advertised in the OpenAPI document."""
        return "1.0.0"

    def startup(self) -> None:
        """The blocking model build, run on a background thread after config validation.

        Default: load the model service.
        """
        self.model_service().load()

    async def after_load(self) -> None:
        """Async completion of the build, on the serving loop, before the server reports ready.

        Default: nothing. A server with async machinery on top of its model (bge's batching engine
        and warmup) starts it here; a failure here fails the build like one in `startup()`.
        """

    async def before_shutdown(self) -> None:
        """Async shutdown step, run before `shutdown()`. Default: nothing."""

    def model_components(self) -> list[ModelComponent]:
        """The parts GET /health details, in build order. Default: the model service's parts.

        A server whose `after_load` builds more (bge's batching engine) appends that part.
        """
        return self.model_service().components()

    def shutdown(self) -> None:
        """Shutdown step, always run. Default: unload the model service (safe after a partial start)."""
        self.model_service().unload()

    def health_blocker(self) -> str | None:
        """A reason this host can NEVER serve (no GPU, missing CPU flag), or None. Default: none."""
        return None

    def build_health(self, status: HealthStatus, ready: bool, detail: str | None) -> HealthResponse:
        """Build the GET /health body; override (with `health_response_model`) to add fields.

        Args:
            status (HealthStatus): The computed status.
            ready (bool): Whether the host can serve.
            detail (str | None): Reason when not ready.

        Returns:
            HealthResponse: The body, with the probed device, the build's phase and each part's
                state.
        """
        load_state = self.loader.state
        return HealthResponse(
            status=status.value,
            ready=ready,
            detail=detail,
            device=self.current_device(),
            load=LoadHealth(state=load_state.value, elapsed_seconds=self.loader.elapsed_seconds),
            components=ComponentReport().states(self.model_components(), load_state),
        )

    def configure_middlewares(self, app: FastAPI) -> None:
        """Add the middlewares. Default: gzip above `config.GZIP_MINIMUM_SIZE`."""
        app.add_middleware(GZipMiddleware, minimum_size=self.config.GZIP_MINIMUM_SIZE)

    # =======================
    #   HealthSource port
    # =======================
    def is_ready(self) -> bool:
        """Whether the model service is ready and its build finished (HealthSource port)."""
        return self.model_service().ready and self.loader.state is not LoadState.LOADING

    def load_state(self) -> LoadState:
        """The phase of the background model build (HealthSource port)."""
        return self.loader.state

    def current_device(self) -> str:
        """The probed device string, "cuda" or "cpu" (HealthSource port)."""
        return self.device_probe.device().value

    # =======================
    #   Private Methods
    # =======================
    @asynccontextmanager
    async def _lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        """Startup and shutdown of the app, in narrated steps."""
        _ = app
        try:
            # 1. Log the configuration (secrets are masked by configplusplus), then validate it
            #    fail-fast BEFORE the slow model build: invalid config must abort startup at once.
            self.logger.info(f"START {self.title} (step 1/3: configuration)\n{self.config}")
            self.config.validate()

            # 2. Resolve the device now, before the port opens: a detector may import torch or
            #    paddle (seconds), which on the first GET /health would block the event loop, and so
            #    every request, while the build thread imports the same stack.
            self.logger.info(f"{self.title} (step 2/3: device {self.current_device()})")

            # 3. The model build, in the background: the port opens now, GET /health reports the
            #    build and the loading gate keeps the work routes closed until it succeeded.
            self.logger.info(f"{self.title} (step 3/3: model build in the background)")
            self.loader.start(self.startup, self.after_load)
            self.logger.info(f"END startup of {self.title}: serving, model loading")
            yield
        finally:
            # 4. Abandon a build still running, stop the async machinery, then unload.
            self.logger.info(f"Shutting down {self.title}...")
            try:
                await self.loader.stop()
                await self.before_shutdown()
            finally:
                self.shutdown()

    # =======================
    #   Public Methods
    # =======================
    def create_app(self) -> FastAPI:
        """Assemble the FastAPI application.

        Returns:
            FastAPI: The app, ready for uvicorn.
        """
        # 1. The app and its lifespan.
        app = FastAPI(title=self.title, version=self.version, lifespan=self._lifespan)

        # 2. Cross-cutting wiring: middlewares, the loading gate (health and the OpenAPI pages stay
        #    open during the build), then the exception handlers.
        self.configure_middlewares(app)
        open_paths = {HEALTH_PATH, app.openapi_url, app.docs_url, app.redoc_url}
        open_paths.add(app.swagger_ui_oauth2_redirect_url)
        app.add_middleware(
            LoadingGate,
            loader=self.loader,
            open_paths={path for path in open_paths if path is not None},
            retry_after_seconds=self.loading_retry_after_seconds,
        )
        self.error_handler.install(app)

        # 3. GET /health, then the server's own routes.
        app.include_router(HealthRoute(self, self.health_response_model).router)
        self.build_routes(app)
        return app
