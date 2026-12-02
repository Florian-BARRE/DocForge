# ====== Code Summary ======
# Live-suite bootstrap: probes the real API (http://127.0.0.1:8000) and the compose stores
# (postgres/redis/qdrant/s3 on 10041-10044) once per session, auto-skipping the whole suite when
# the stack is not reachable. Every test in tests/live/ is marked ``live`` (see pytest.ini).
#
# DOCFORGE_TOKEN (the variable tests/rag_eval reads too) authenticates the probe and the client on a
# stack with AUTH_ENABLED=true. DOCFORGE_LIVE_REQUIRED=1 turns the auto-skip into a failure: a CI job
# that stood the stack up must never go green on a suite that silently skipped.

# ====== Standard Library Imports ======
import os
import socket

# ====== Third-Party Library Imports ======
import httpx
import pytest

# DOCFORGE_LIVE_API_URL points the suite at another stack's API (e.g. a stack whose stores are not
# published on the host): only the API is probed then, it is the stores' gateway.
API_BASE_URL = os.environ.get("DOCFORGE_LIVE_API_URL", "http://127.0.0.1:8000")
_CUSTOM_API_URL = "DOCFORGE_LIVE_API_URL" in os.environ
_TOKEN = os.environ.get("DOCFORGE_TOKEN", "")
_AUTH_HEADERS = {"Authorization": f"Bearer {_TOKEN}"} if _TOKEN else {}
_LIVE_REQUIRED = os.environ.get("DOCFORGE_LIVE_REQUIRED") == "1"
STORE_PORTS = {"postgres": 10041, "redis": 10042, "qdrant": 10043, "s3": 10044}


def _tcp_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _api_reachable() -> bool:
    try:
        response = httpx.get(f"{API_BASE_URL}/api/v1/pipelines", headers=_AUTH_HEADERS, timeout=2.0)
        return response.status_code == 200
    except httpx.HTTPError:
        return False


def pytest_collection_modifyitems(config, items) -> None:
    """Mark every collected test in tests/live/ with the 'live' marker automatically."""
    for item in items:
        item.add_marker(pytest.mark.live)


@pytest.fixture(scope="session", autouse=True)
def _skip_if_stack_down() -> None:
    stores_down = (
        []
        if _CUSTOM_API_URL
        else [name for name, port in STORE_PORTS.items() if not _tcp_open("127.0.0.1", port)]
    )
    api_up = _api_reachable()
    if stores_down or not api_up:
        reason = f"live stack unreachable (api_up={api_up}, stores_down={stores_down})"
        if _LIVE_REQUIRED:
            pytest.fail(f"{reason} and DOCFORGE_LIVE_REQUIRED=1", pytrace=False)
        pytest.skip(f"{reason} — skipping tests/live")


@pytest.fixture(scope="session")
def api_client() -> httpx.Client:
    """An httpx client bound to the real running API (authenticated when DOCFORGE_TOKEN is set)."""
    with httpx.Client(base_url=API_BASE_URL, headers=_AUTH_HEADERS, timeout=30.0) as client:
        yield client
