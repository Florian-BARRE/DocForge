# ====== Code Summary ======
# AuthMiddleware — the pure ASGI authN gate: non-HTTP scopes and public paths pass through untouched, an
# auth-off request gets the synthetic root principal injected, and a missing credential on a gated path
# short-circuits with 401 before the wrapped app is reached. Built over the app's shared authenticator
# and rate-limit settings (wired at boot); no live store.

from backend.context import CONTEXT
from backend.libs.auth.middleware import AuthMiddleware


def _gate(downstream) -> AuthMiddleware:
    """The gate over the app's shared authenticator + rate-limit settings, wrapping ``downstream``."""
    return AuthMiddleware(downstream, CONTEXT.authenticator, CONTEXT.rate_limit_settings)


def _asgi_http_scope(path: str) -> dict:
    """A minimal ASGI HTTP scope carrying just the fields the middleware reads."""
    return {"type": "http", "path": path, "headers": []}


async def _drain(*_args, **_kwargs) -> dict:
    """A no-op ASGI receive channel (the middleware never pulls the body itself)."""
    return {"type": "http.request", "body": b"", "more_body": False}


class _SendRecorder:
    """Captures the ASGI messages a short-circuit response sends back to the client."""

    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def __call__(self, message: dict) -> None:
        self.messages.append(message)

    @property
    def status(self) -> int | None:
        for message in self.messages:
            if message["type"] == "http.response.start":
                return message["status"]
        return None


async def test_middleware_passes_non_http_scope_through(fastapi_app) -> None:
    called = {"downstream": False}

    async def downstream(scope, receive, send) -> None:
        called["downstream"] = True

    await _gate(downstream)({"type": "websocket"}, _drain, _SendRecorder())

    assert called["downstream"] is True


async def test_middleware_passes_public_path_through_without_auth(fastapi_app) -> None:
    seen = {"scope": None}

    async def downstream(scope, receive, send) -> None:
        seen["scope"] = scope

    await _gate(downstream)(_asgi_http_scope("/scalar"), _drain, _SendRecorder())

    # Public paths never get a principal injected — they were not authenticated.
    assert seen["scope"] is not None
    assert "principal" not in seen["scope"].get("state", {})


async def test_middleware_injects_synthetic_principal_when_auth_off(
    fastapi_app, monkeypatch
) -> None:
    monkeypatch.setattr(CONTEXT.auth_settings, "enabled", False)
    seen = {"scope": None}

    async def downstream(scope, receive, send) -> None:
        seen["scope"] = scope

    await _gate(downstream)(_asgi_http_scope("/api/v1/collections"), _drain, _SendRecorder())

    principal = seen["scope"]["state"]["principal"]
    assert principal.is_full_access is True


async def test_middleware_short_circuits_401_before_downstream(fastapi_app, monkeypatch) -> None:
    monkeypatch.setattr(CONTEXT.auth_settings, "enabled", True)
    called = {"downstream": False}

    async def downstream(scope, receive, send) -> None:
        called["downstream"] = True

    recorder = _SendRecorder()
    # No Authorization header on a gated path → 401, and the wrapped app is never reached.
    await _gate(downstream)(_asgi_http_scope("/api/v1/collections"), _drain, recorder)

    assert recorder.status == 401
    assert called["downstream"] is False
