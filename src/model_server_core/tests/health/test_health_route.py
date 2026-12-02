# ====== Code Summary ======
# Behaviour of GET /health through a TrivialModelServer: 503 "loading" until the service is built, 200
# "ok" once ready, 503 "unhealthy" when a server-specific blocker applies (checked first) or the
# background build failed (its cause never in the body), the probed device and the build's detail in
# every body, and a richer body model when the server declares one.

# ====== Standard Library Imports ======
import threading

# ====== Third-Party Library Imports ======
from fastapi.testclient import TestClient

# ====== Internal Project Imports ======
from model_server_core import LOAD_FAILED_DETAIL, DeviceProbe
from support.fakes.fake_cuda_detector import FakeCudaDetector
from support.fakes.fake_model_service import FakeModelService
from support.fakes.trivial_model_server import TrivialModelServer


def test_loading_until_the_service_is_ready() -> None:
    server = TrivialModelServer(FakeModelService(ready_after_load=False))

    with TestClient(server.create_app()) as client:
        response = client.get("/health")

    assert response.status_code == 503
    body = response.json()
    assert (body["status"], body["ready"]) == ("loading", False)
    assert body["detail"]


def test_ok_once_the_service_is_ready() -> None:
    server = TrivialModelServer()

    with TestClient(server.create_app()) as client:
        assert server.loader.wait(5)
        response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    elapsed = body["load"].pop("elapsed_seconds")
    assert isinstance(elapsed, float) and elapsed >= 0
    assert body == {
        "status": "ok",
        "ready": True,
        "detail": None,
        "device": "cpu",
        "load": {"state": "loaded"},
        "components": [{"name": "model", "state": "ready"}],
        "model_name": "trivial",
    }


def test_loading_while_the_build_runs_with_the_part_being_built() -> None:
    gate = threading.Event()
    server = TrivialModelServer(FakeModelService(gate=gate))

    with TestClient(server.create_app()) as client:
        during = client.get("/health")
        gate.set()
        assert server.loader.wait(5)
        after = client.get("/health")

    assert during.status_code == 503
    assert during.json()["status"] == "loading"
    assert during.json()["load"]["state"] == "loading"
    assert during.json()["components"] == [{"name": "model", "state": "loading"}]
    assert after.status_code == 200


def test_a_failed_build_is_unhealthy_and_never_serves_its_cause() -> None:
    server = TrivialModelServer(FakeModelService(fail_on_load=True))

    with TestClient(server.create_app()) as client:
        assert server.loader.wait(5)
        response = client.get("/health")

    assert response.status_code == 503
    body = response.json()
    assert (body["status"], body["ready"], body["detail"]) == (
        "unhealthy",
        False,
        LOAD_FAILED_DETAIL,
    )
    assert body["load"]["state"] == "failed"
    assert body["components"] == [{"name": "model", "state": "failed"}]
    assert "weights.bin" not in response.text


def test_a_blocker_wins_over_readiness_and_is_the_detail() -> None:
    server = TrivialModelServer(blocker="CPU lacks AVX support")

    with TestClient(server.create_app()) as client:
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["status"] == "unhealthy"
    assert response.json()["detail"] == "CPU lacks AVX support"
    assert response.json()["ready"] is False


def test_the_device_comes_from_the_injected_probe() -> None:
    server = TrivialModelServer(device_probe=DeviceProbe([FakeCudaDetector(True)]))

    with TestClient(server.create_app()) as client:
        assert client.get("/health").json()["device"] == "cuda"


def test_health_is_documented_with_the_servers_richer_model() -> None:
    schema = TestClient(TrivialModelServer().create_app()).get("/openapi.json").json()

    health = schema["paths"]["/health"]["get"]["responses"]["200"]["content"]["application/json"]
    assert health["schema"]["$ref"].endswith("TrivialHealthResponse")
