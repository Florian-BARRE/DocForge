# ====== Code Summary ======
# Behaviour of the ModelServer base through a trivial concrete subclass (a "5th server"): the abstract
# contract, the assembled app (title, version, routes, health), the lifespan (validate, then the model
# build in the background with the port open, shutdown always), the guards wired from the config, the
# typed 500, gzip and the injectable parts. The loading gate itself: tests/loading.

# ====== Standard Library Imports ======
import threading
import time

# ====== Third-Party Library Imports ======
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loggerplusplus.testing import capture

# ====== Internal Project Imports ======
from model_server_core import (
    DeviceProbe,
    LoadState,
    ModelServer,
    ProcessExit,
    ServerErrorHandler,
)
from support.fakes.fake_cuda_detector import FakeCudaDetector
from support.fakes.fake_model_service import FakeModelService
from support.fakes.trivial_model_server import TrivialModelServer, TrivialServerConfig


# ── The abstract contract ──────────────────────────────────────────────────────
def test_the_base_class_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError, match="abstract"):
        ModelServer(TrivialServerConfig)  # type: ignore[abstract]


def test_a_subclass_missing_a_member_stays_abstract() -> None:
    class Incomplete(ModelServer[TrivialServerConfig]):
        @property
        def title(self) -> str:
            return "incomplete"

    with pytest.raises(TypeError, match="abstract"):
        Incomplete(TrivialServerConfig)  # type: ignore[abstract]


# ── The assembled app ──────────────────────────────────────────────────────────
def test_the_app_carries_the_servers_title_version_and_routes() -> None:
    app = TrivialModelServer().create_app()

    schema = TestClient(app).get("/openapi.json").json()

    assert schema["info"]["title"] == "Trivial model server"
    assert schema["info"]["version"] == "9.9.9"
    assert {"/health", "/echo", "/check-pdf", "/boom", "/invalid"} <= set(schema["paths"])


def test_the_default_version_is_one_point_zero() -> None:
    class Minimal(TrivialModelServer):
        version = ModelServer.version

    assert Minimal().create_app().version == "1.0.0"


def test_each_create_app_call_builds_an_independent_app() -> None:
    server = TrivialModelServer()

    assert isinstance(server.create_app(), FastAPI)
    assert server.create_app() is not server.create_app()


# ── The lifespan ───────────────────────────────────────────────────────────────
def test_startup_validates_the_config_then_loads_and_shutdown_unloads() -> None:
    server = TrivialModelServer()

    with TestClient(server.create_app()):
        assert server.loader.wait(5)
        assert server.events == ["startup"]
        assert server.service.calls == ["load"]
        assert server.service.ready is True

    assert server.events == ["startup", "shutdown"]
    assert server.service.calls == ["load", "unload"]


def test_startup_is_narrated_in_the_logs() -> None:
    server = TrivialModelServer()
    with capture(level="INFO") as logs:
        with TestClient(server.create_app()):
            assert server.loader.wait(5)

    assert "START Trivial model server" in logs
    assert "END startup of Trivial model server" in logs
    assert "START model build of Trivial model server" in logs
    assert "END model build of Trivial model server: loaded" in logs
    assert "Shutting down Trivial model server" in logs


def test_an_invalid_config_aborts_startup_before_the_model_is_built() -> None:
    class BadConfig(TrivialServerConfig):
        SERVER_PORT = 0

    server = TrivialModelServer()
    server.config = BadConfig

    with pytest.raises(ValueError, match="SERVER_PORT"):
        with TestClient(server.create_app()):
            pass

    assert "load" not in server.service.calls
    assert server.events == ["shutdown"]  # shutdown still runs, and unload is a safe no-op


def test_a_failing_model_load_logs_the_cause_then_calls_the_failure_handler() -> None:
    # In production the handler is a ProcessExit (non-zero exit, the restart policy retries); the
    # trivial server records it instead, so the state it leaves can be checked.
    server = TrivialModelServer(FakeModelService(fail_on_load=True))

    with capture(level="ERROR") as logs:
        with TestClient(server.create_app()) as client:
            assert server.loader.wait(5)
            assert server.events == ["startup", "build_failed"]
            assert client.get("/health").json()["status"] == "unhealthy"

    assert "END model build of Trivial model server: FAILED" in logs
    assert "weights.bin" in logs
    assert server.events == ["startup", "build_failed", "shutdown"]
    assert server.service.calls == ["load", "unload"]


def test_the_default_failure_handler_is_a_process_exit() -> None:
    class Plain(ModelServer[TrivialServerConfig]):
        title = "plain"

        def model_service(self) -> FakeModelService:
            return FakeModelService()

        def build_routes(self, app: FastAPI) -> None:
            pass

    assert isinstance(Plain(TrivialServerConfig).loader.on_failed, ProcessExit)


def test_leaving_during_the_build_stops_promptly_and_still_shuts_down() -> None:
    class Hooked(TrivialModelServer):
        async def before_shutdown(self) -> None:
            self.events.append("before_shutdown")

    gate = threading.Event()
    server = Hooked(FakeModelService(gate=gate))
    try:
        started = time.monotonic()
        with TestClient(server.create_app()) as client:
            assert client.get("/health").json()["load"]["state"] == "loading"
        elapsed = time.monotonic() - started

        assert elapsed < 2  # the build blocks for up to 10 s: shutdown did not wait for it
        assert server.loader.state is LoadState.LOADING
        assert server.events[-2:] == ["before_shutdown", "shutdown"]
        assert "unload" in server.service.calls
    finally:
        gate.set()  # let the daemon build thread end


def test_the_device_is_resolved_before_serving_never_on_a_health_request() -> None:
    class SlowDetector(FakeCudaDetector):
        """A detector that takes the time of a torch import."""

        def is_cuda_available(self) -> bool:
            time.sleep(0.5)
            return super().is_cuda_available()

    detector = SlowDetector()
    server = TrivialModelServer(device_probe=DeviceProbe([detector]))

    with TestClient(server.create_app()) as client:
        assert detector.calls == 1  # probed by the lifespan, before the first request
        started = time.monotonic()
        assert client.get("/health").json()["device"] == "cpu"
        assert time.monotonic() - started < 0.4

    assert detector.calls == 1


def test_the_async_hooks_run_after_the_build_and_before_the_unload() -> None:
    class Hooked(TrivialModelServer):
        async def after_load(self) -> None:
            self.events.append("after_load")

        async def before_shutdown(self) -> None:
            self.events.append("before_shutdown")

    server = Hooked()
    with TestClient(server.create_app()) as client:
        assert server.loader.wait(5)
        assert client.get("/health").status_code == 200

    assert server.events == ["startup", "after_load", "before_shutdown", "shutdown"]


def test_a_failing_after_load_fails_the_build() -> None:
    class Broken(TrivialModelServer):
        async def after_load(self) -> None:
            raise RuntimeError("engine could not start")

    server = Broken()
    with TestClient(server.create_app()) as client:
        assert server.loader.wait(5)
        assert client.get("/health").json()["status"] == "unhealthy"
        assert client.post("/echo", content=b"x").status_code == 503

    assert server.service.calls == ["load", "unload"]


# ── The guards, wired from the config ──────────────────────────────────────────
def test_the_body_guard_takes_its_cap_from_the_config() -> None:
    server = TrivialModelServer()
    assert server.body_guard.max_bytes == TrivialServerConfig.MAX_BODY_BYTES == 16

    with TestClient(server.create_app()) as client:
        assert client.post("/echo", content=b"x" * 16).status_code == 200
        assert client.post("/echo", content=b"x" * 17).status_code == 413
        assert client.post("/echo", content=b"").status_code == 422


def test_the_input_validator_takes_its_cap_from_the_config_and_maps_to_422() -> None:
    server = TrivialModelServer()
    assert server.input_validator.max_bytes == 16

    with TestClient(server.create_app()) as client:
        # Reaches the route's InvalidInputError handler (a route raising it) -> clean 422.
        response = client.get("/invalid")

    assert response.status_code == 422
    assert response.json() == {"detail": {"error": "request body is not a decodable PDF"}}


# ── The typed 500 ──────────────────────────────────────────────────────────────
def test_an_unexpected_route_error_is_a_typed_500_logged_with_its_correlation_id() -> None:
    server = TrivialModelServer(error_handler=ServerErrorHandler(id_factory=lambda: "cid-42"))

    with capture(level="ERROR") as logs:
        with TestClient(server.create_app(), raise_server_exceptions=False) as client:
            response = client.get("/boom")

    assert response.status_code == 500
    assert response.json()["detail"]["correlation_id"] == "cid-42"
    assert "weights.bin" not in response.text
    assert "correlation_id=cid-42" in logs
    assert "weights.bin" in logs


# ── The middlewares ────────────────────────────────────────────────────────────
def test_large_responses_are_gzipped_above_the_configured_minimum() -> None:
    class ChattyConfig(TrivialServerConfig):
        GZIP_MINIMUM_SIZE = 10

    server = TrivialModelServer()
    server.config = ChattyConfig

    with TestClient(server.create_app()) as client:
        response = client.get("/openapi.json", headers={"accept-encoding": "gzip"})

    assert response.headers["content-encoding"] == "gzip"


def test_small_responses_skip_gzip() -> None:
    server = TrivialModelServer()
    server.config = type("QuietConfig", (TrivialServerConfig,), {"GZIP_MINIMUM_SIZE": 10_000_000})

    with TestClient(server.create_app()) as client:
        response = client.get("/health", headers={"accept-encoding": "gzip"})

    assert "content-encoding" not in response.headers


# ── Injection ──────────────────────────────────────────────────────────────────
def test_the_default_device_probe_is_the_torch_free_driver_probe() -> None:
    assert isinstance(TrivialModelServer().device_probe, DeviceProbe)


def test_an_injected_device_probe_is_used() -> None:
    probe = DeviceProbe([FakeCudaDetector(True)])

    assert TrivialModelServer(device_probe=probe).current_device() == "cuda"
