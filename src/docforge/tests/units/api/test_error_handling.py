# ====== Code Summary ======
# auto_handle_errors turns an unhandled exception into a 500 whose detail is gated on the INJECTED debug
# switch (CONTEXT.route_settings.service.debug_mode): off, the client sees only a generic message, never
# the exception text (which may carry a secret or an internal URL); on, it sees the breakdown. An
# HTTPException passes through untouched, for async and sync handlers alike.

# ====== Standard Library Imports ======
from typing import NoReturn

# ====== Third-Party Library Imports ======
import pytest
from fastapi import HTTPException

# ====== Internal Project Imports ======
from backend import CONTEXT
from backend.utils.error_handling import auto_handle_errors

# A sensitive value an exception might carry: it must never reach a production response.
_LEAKY_MESSAGE = "connect failed: http://internal-host:9000 token=sk-FAKE-1234"  # gitleaks:allow


@auto_handle_errors
async def _failing_async() -> NoReturn:
    raise RuntimeError(_LEAKY_MESSAGE)


@auto_handle_errors
def _failing_sync() -> NoReturn:
    raise RuntimeError(_LEAKY_MESSAGE)


@auto_handle_errors
async def _refusing_async() -> NoReturn:
    raise HTTPException(status_code=409, detail="conflict")


async def test_debug_off_serves_a_generic_detail(fastapi_app, monkeypatch) -> None:
    monkeypatch.setattr(CONTEXT.route_settings.service, "debug_mode", False)

    with pytest.raises(HTTPException) as excinfo:
        await _failing_async()

    assert excinfo.value.status_code == 500
    assert excinfo.value.detail == "Internal server error"
    assert "sk-FAKE-1234" not in str(excinfo.value.detail)


def test_debug_off_serves_a_generic_detail_for_a_sync_handler(fastapi_app, monkeypatch) -> None:
    monkeypatch.setattr(CONTEXT.route_settings.service, "debug_mode", False)

    with pytest.raises(HTTPException) as excinfo:
        _failing_sync()

    assert excinfo.value.status_code == 500
    assert excinfo.value.detail == "Internal server error"


async def test_debug_on_serves_the_breakdown(fastapi_app, monkeypatch) -> None:
    monkeypatch.setattr(CONTEXT.route_settings.service, "debug_mode", True)

    with pytest.raises(HTTPException) as excinfo:
        await _failing_async()

    assert excinfo.value.status_code == 500
    assert excinfo.value.detail["error"] == _LEAKY_MESSAGE
    assert excinfo.value.detail["function"] == "_failing_async"


async def test_http_exception_passes_through(fastapi_app) -> None:
    with pytest.raises(HTTPException) as excinfo:
        await _refusing_async()

    assert excinfo.value.status_code == 409
    assert excinfo.value.detail == "conflict"
