# ====== Code Summary ======
# The ASGI side of the idempotency middleware tests: a downstream handler that records each run and
# can be held, fail or answer a chosen status; the middleware built over it with injected settings;
# and one keyed POST sent through it, returning (status, body, headers).

import asyncio
import uuid
from types import SimpleNamespace

from backend.libs.auth.principal import AuthPrincipal
from backend.libs.idempotency import IdempotencyMiddleware, IdempotencySettings

KEY = "export-nightly-2026-12-03"


def principal() -> AuthPrincipal:
    key = SimpleNamespace(id=uuid.UUID(int=1), name="ci", permissions=None)
    user = SimpleNamespace(id=uuid.UUID(int=2), username="ci")
    return AuthPrincipal(user=user, key=key, is_full_access=False)


class HeldHandler:
    """A downstream app recording each run; the first run can be held until released, or raise after
    a delay; each run answers its chosen status."""

    def __init__(self) -> None:
        self.runs: list[str] = []
        self.hold: asyncio.Event | None = None
        self.fails_after: float | None = None
        self.statuses: list[int] = []

    async def __call__(self, scope, receive, send) -> None:
        run = len(self.runs)
        self.runs.append(scope["path"])
        if run == 0 and self.hold is not None:
            await self.hold.wait()
        if run == 0 and self.fails_after is not None:
            await asyncio.sleep(self.fails_after)
            raise RuntimeError("handler failed")
        status = self.statuses[run] if run < len(self.statuses) else 202
        body = f'{{"run":{run},"path":"{scope["path"]}"}}'.encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})


def keyed_middleware(
    handler: HeldHandler, *, inprogress_ttl_seconds: int = 300
) -> IdempotencyMiddleware:
    settings = IdempotencySettings(
        enabled=True,
        ttl_hours=24,
        inprogress_ttl_seconds=inprogress_ttl_seconds,
        max_body_bytes=1024 * 1024,
    )
    return IdempotencyMiddleware(handler, settings)


async def call_keyed(middleware, path: str, body: bytes = b"") -> tuple[int, bytes, dict]:
    """Send one keyed POST through the middleware; return (status, body, headers)."""
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [(b"idempotency-key", KEY.encode())],
        "state": {"principal": principal()},
    }
    sent: list[dict] = []

    async def _receive() -> dict:
        return {"type": "http.request", "body": body, "more_body": False}

    async def _send(message) -> None:
        sent.append(message)

    await middleware(scope, _receive, _send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], payload, dict(start.get("headers", []))


__all__ = ["KEY", "HeldHandler", "call_keyed", "keyed_middleware", "principal"]
