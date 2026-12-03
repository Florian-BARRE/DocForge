# ====== Code Summary ======
# Behaviour of the loading gate through a TrivialModelServer whose model build is held on a gate: the
# port serves while the model builds, a work route answers 503 + Retry-After during the build and 200
# once it succeeded, a 503 without Retry-After (and without the cause) after a failed build, GET
# /health and the OpenAPI pages stay open, and an app whose lifespan never ran is not gated.

# ====== Standard Library Imports ======
import threading

# ====== Third-Party Library Imports ======
from fastapi.testclient import TestClient

# ====== Internal Project Imports ======
from model_server_core import LOAD_FAILED_MESSAGE, LOADING_MESSAGE
from support.fakes.fake_model_service import FakeModelService
from support.fakes.trivial_model_server import TrivialModelServer


def test_work_routes_answer_503_with_retry_after_until_the_build_succeeds() -> None:
    gate = threading.Event()
    server = TrivialModelServer(FakeModelService(gate=gate))

    with TestClient(server.create_app()) as client:
        during = client.post("/echo", content=b"x")
        gate.set()
        assert server.loader.wait(5)
        after = client.post("/echo", content=b"x")

    assert during.status_code == 503
    assert during.headers["Retry-After"] == str(TrivialModelServer.loading_retry_after_seconds)
    assert during.json() == {"detail": {"error": LOADING_MESSAGE}}
    assert after.status_code == 200
    assert after.json() == {"size": 1}


def test_health_and_the_openapi_pages_stay_open_during_the_build() -> None:
    gate = threading.Event()
    server = TrivialModelServer(FakeModelService(gate=gate))

    try:
        with TestClient(server.create_app()) as client:
            assert client.get("/health").status_code == 503  # answered, reporting "loading"
            assert client.get("/openapi.json").status_code == 200
            assert client.get("/docs").status_code == 200
    finally:
        gate.set()


def test_after_a_failed_build_work_routes_answer_503_without_retry_after_nor_cause() -> None:
    server = TrivialModelServer(FakeModelService(fail_on_load=True))

    with TestClient(server.create_app()) as client:
        assert server.loader.wait(5)
        response = client.post("/echo", content=b"x")

    assert response.status_code == 503
    assert "Retry-After" not in response.headers
    assert response.json() == {"detail": {"error": LOAD_FAILED_MESSAGE}}
    assert "weights.bin" not in response.text


def test_an_app_whose_lifespan_never_ran_is_not_gated() -> None:
    # A test client without its lifespan, over a service already built: nothing is loading.
    server = TrivialModelServer()
    server.service.load()

    response = TestClient(server.create_app()).post("/echo", content=b"x")

    assert response.status_code == 200


def test_the_loading_text_is_the_one_clients_tell_a_start_by() -> None:
    # DocForge tells this 503 ("still loading": wait, then send) from a busy server's 503 ("server
    # overloaded": never resend) by this exact text (its LOADING_ERROR, nodes/model_server): changing
    # it turns every start into a failure on the client side.
    assert LOADING_MESSAGE == "model is still loading — try again shortly"
