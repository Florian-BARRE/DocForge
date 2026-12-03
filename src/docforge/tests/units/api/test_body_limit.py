# ====== Code Summary ======
# The request-body ceiling of the multipart upload routes (libs/bodylimit). FastAPI parses and spools
# a multipart body to disk BEFORE the handler runs, so a handler-side cap protects neither the disk nor
# the bandwidth: the gate must refuse a body declared over the ceiling without reading a byte, and cut
# a body that crosses it mid-stream (chunked, no Content-Length) before the rest is received. These
# tests drive the gate at the ASGI level and count what was read from the client, on a small app with
# tiny ceilings and on the real app; a guard fails when a new multipart route is left uncapped.

# ====== Standard Library Imports ======
import asyncio
import re

# ====== Third-Party Library Imports ======
import pytest
from fastapi import FastAPI, File, UploadFile

# ====== Internal Project Imports ======
from backend.libs.bodylimit import (
    MULTIPART_ALLOWANCE_BYTES,
    BodyLimitMiddleware,
    BodyLimitRule,
    BodyLimitRules,
)

_BOUNDARY = "testboundary"
_CHUNK = 16 * 1024


# ---------------------- ASGI driver ---------------------- #


class _Client:
    """Feeds a request body to an ASGI app chunk by chunk, counting what the app actually pulled."""

    def __init__(self, body: bytes, chunk: int = _CHUNK) -> None:
        self._chunks = [body[i : i + chunk] for i in range(0, len(body), chunk)] or [b""]
        self.pulled_bytes = 0
        self.status: int | None = None
        self.response_body = b""

    async def receive(self) -> dict:
        if not self._chunks:
            return {"type": "http.disconnect"}
        chunk = self._chunks.pop(0)
        self.pulled_bytes += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": bool(self._chunks)}

    async def send(self, message: dict) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
        elif message["type"] == "http.response.body":
            self.response_body += message.get("body", b"")


def _multipart(payload: bytes) -> bytes:
    """One ``file`` part carrying ``payload``."""
    return (
        (
            f'--{_BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="a.bin"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        + payload
        + f"\r\n--{_BOUNDARY}--\r\n".encode()
    )


def _call(app, path: str, body: bytes, *, declared: int | None, method: str = "POST") -> _Client:
    """Run one request through ``app``; ``declared`` is the Content-Length header (None = chunked)."""
    headers = [(b"content-type", f"multipart/form-data; boundary={_BOUNDARY}".encode())]
    if declared is not None:
        headers.append((b"content-length", str(declared).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
        "state": {},
    }
    client = _Client(body)
    asyncio.run(app(scope, client.receive, client.send))
    return client


# ---------------------- A small app with tiny ceilings ---------------------- #

_LIMIT = 64 * 1024


def _small_app() -> tuple[FastAPI, dict]:
    """An upload route capped at ``_LIMIT`` bytes, and one uncapped; records what reached handlers."""
    seen: dict = {}
    app = FastAPI()

    @app.post("/capped")
    async def capped(file: UploadFile = File(...)) -> dict:
        seen["capped"] = len(await file.read())
        return {"ok": True}

    @app.post("/open")
    async def open_route(file: UploadFile = File(...)) -> dict:
        seen["open"] = len(await file.read())
        return {"ok": True}

    rules = BodyLimitRules([BodyLimitRule("POST", re.compile(r"/capped"), _LIMIT)])
    app.add_middleware(BodyLimitMiddleware, rules=rules)
    return app, seen


def test_declared_body_over_the_ceiling_is_413_before_a_byte_is_read() -> None:
    app, seen = _small_app()
    body = _multipart(b"x" * (4 * _LIMIT))

    client = _call(app, "/capped", body, declared=len(body))

    assert client.status == 413
    assert client.pulled_bytes == 0
    assert "capped" not in seen
    assert b"exceeds the limit" in client.response_body


def test_chunked_body_crossing_the_ceiling_is_cut_mid_stream() -> None:
    app, seen = _small_app()
    body = _multipart(b"x" * (16 * _LIMIT))

    client = _call(app, "/capped", body, declared=None)

    # The parser stopped at the crossing: the rest of the body was never pulled from the client.
    assert client.status == 413
    assert client.pulled_bytes <= _LIMIT + _CHUNK
    assert "capped" not in seen


def test_body_declared_small_but_streaming_more_is_cut_too() -> None:
    app, seen = _small_app()
    body = _multipart(b"x" * (16 * _LIMIT))

    client = _call(app, "/capped", body, declared=100)

    assert client.status == 413
    assert client.pulled_bytes <= _LIMIT + _CHUNK
    assert "capped" not in seen


def test_body_under_the_ceiling_reaches_the_handler_whole() -> None:
    app, seen = _small_app()
    body = _multipart(b"x" * (_LIMIT // 2))

    client = _call(app, "/capped", body, declared=len(body))

    assert client.status == 200
    assert seen["capped"] == _LIMIT // 2


def test_uncapped_route_and_other_methods_pass_through() -> None:
    app, seen = _small_app()
    body = _multipart(b"x" * (4 * _LIMIT))

    client = _call(app, "/open", body, declared=len(body))

    assert client.status == 200
    assert seen["open"] == 4 * _LIMIT
    assert (
        BodyLimitRules([BodyLimitRule("POST", re.compile("/capped"), 1)]).rule_for("GET", "/capped")
        is None
    )


def test_crossing_under_an_outer_body_reader_is_answered_413() -> None:
    """A reader that is not FastAPI's parser (the idempotency body buffer) gets the 413 from the gate."""

    async def raw_reader(scope, receive, send) -> None:
        while (await receive()).get("more_body"):
            pass
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"read"})

    rules = BodyLimitRules([BodyLimitRule("POST", re.compile(r"/capped"), _LIMIT)])
    gate = BodyLimitMiddleware(raw_reader, rules)

    client = _call(gate, "/capped", b"x" * (16 * _LIMIT), declared=None)

    assert client.status == 413
    assert client.pulled_bytes <= _LIMIT + _CHUNK


def test_non_positive_ceiling_fails_the_boot() -> None:
    with pytest.raises(ValueError, match="document_max_bytes"):
        BodyLimitRules.for_upload_routes(
            document_max_bytes=0, import_max_bytes=1, preview_max_bytes=1
        )


def test_upload_routes_get_their_ceiling_plus_the_framing_and_their_historical_status() -> None:
    """Each route keeps the status its own size check always answered (published clients map 422 to
    their validation error): 422 for a document and a preview source, 413 for an import bundle."""
    rules = BodyLimitRules.for_upload_routes(
        document_max_bytes=10, import_max_bytes=20, preview_max_bytes=30
    )
    expected = {
        "/api/v1/documents": (10, 422),
        "/api/v1/collections/import": (20, 413),
        "/api/v1/collections/abc/pipeline/preview": (30, 422),
        "/api/v1/collections/abc/pipeline/preview/jobs": (30, 422),
    }

    for path, (ceiling, status) in expected.items():
        rule = rules.rule_for("POST", path)
        assert rule is not None, path
        assert (rule.max_bytes, rule.status_code) == (ceiling + MULTIPART_ALLOWANCE_BYTES, status)
    assert rules.rule_for("POST", "/api/v1/documents/abc/reingest") is None
    assert rules.rule_for("GET", "/api/v1/documents") is None


# ---------------------- The real app ---------------------- #


def _real_rules(fastapi_app) -> BodyLimitRules:
    """The rules the composition root handed to the real app's body-limit gate."""
    gates = [m for m in fastapi_app.user_middleware if m.cls is BodyLimitMiddleware]
    assert len(gates) == 1, "the app must mount exactly one body-limit gate"
    return gates[0].kwargs["rules"]


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/api/v1/documents", 422),
        ("/api/v1/collections/import", 413),
        ("/api/v1/collections/c1/pipeline/preview", 422),
    ],
)
def test_real_upload_route_refuses_an_oversized_body_before_reading_it(
    fastapi_app, path, status
) -> None:
    oversized = _real_rules(fastapi_app).rule_for("POST", path).max_bytes + 1

    client = _call(fastapi_app, path, _multipart(b"x"), declared=oversized)

    assert client.status == status, client.response_body
    assert b"exceeds the limit" in client.response_body
    assert client.pulled_bytes == 0


def test_every_multipart_route_is_capped(fastapi_app) -> None:
    """Structure guard: a route that receives a multipart body has a ceiling in the gate's rules."""
    rules = _real_rules(fastapi_app)
    uncapped = []
    for path, operations in fastapi_app.openapi()["paths"].items():
        for method, operation in operations.items():
            content = operation.get("requestBody", {}).get("content", {})
            if "multipart/form-data" not in content:
                continue
            concrete = re.sub(r"\{[^}]+\}", "x", path)
            if rules.rule_for(method.upper(), concrete) is None:
                uncapped.append(f"{method.upper()} {path}")

    assert not uncapped, f"multipart route(s) without a body ceiling: {uncapped}"
