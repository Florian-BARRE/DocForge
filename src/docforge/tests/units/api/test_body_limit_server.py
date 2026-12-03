# ====== Code Summary ======
# The body-limit gate behind a REAL HTTP server. An ASGI-level test cannot see how the server and the
# client behave around a refusal sent while the client is still writing: a refusal that forces the
# connection closed reaches a client that writes its whole body first (httpx, the SDK) as a connection
# reset instead of the 422 — depending on timing, so a plain post does not show it reliably. These
# tests serve a capped upload route with uvicorn on a loopback socket: httpx posts an over-ceiling body
# (declared length and chunked) and gets the refusal, and a raw client checks the deterministic part —
# the refused connection stays open, the server discards the rest of the body, and the same connection
# answers the next request.

# ====== Standard Library Imports ======
import importlib.util
import re
import socket
import threading
import time
from collections.abc import Iterator

# ====== Third-Party Library Imports ======
import httpx
import pytest
import uvicorn
from fastapi import FastAPI, File, UploadFile

# ====== Internal Project Imports ======
from backend.libs.bodylimit import BodyLimitMiddleware, BodyLimitRule, BodyLimitRules

_LIMIT = 1024 * 1024
# Far past the socket buffers, so the server answers while the client is still sending.
_BODY_BYTES = 64 * 1024 * 1024
_HTTP_IMPLEMENTATIONS = ["h11"] + (["httptools"] if importlib.util.find_spec("httptools") else [])


def _capped_app(seen: dict) -> FastAPI:
    """An upload route capped at ``_LIMIT`` with the 422 a document upload answers."""
    app = FastAPI()

    @app.post("/capped")
    async def capped(file: UploadFile = File(...)) -> dict:
        seen["handler"] = True
        return {"ok": True}

    rules = BodyLimitRules([BodyLimitRule("POST", re.compile(r"/capped"), _LIMIT, status_code=422)])
    app.add_middleware(BodyLimitMiddleware, rules=rules)
    return app


@pytest.fixture(params=_HTTP_IMPLEMENTATIONS)
def served(request) -> Iterator[tuple[str, dict]]:
    """Serve the capped app with uvicorn on a free loopback port; yield its base URL + handler record."""
    seen: dict = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(_capped_app(seen), http=request.param, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}", seen
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def _multipart() -> tuple[bytes, str]:
    """A ``_BODY_BYTES`` file part and its content type."""
    boundary = "serverboundary"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="big.bin"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    body = head + b"x" * _BODY_BYTES + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def test_declared_over_ceiling_body_gets_the_422_not_a_connection_reset(served) -> None:
    """What the SDK sends for a file of known size: an exact Content-Length, the whole body first."""
    base_url, seen = served
    body, content_type = _multipart()

    response = httpx.post(
        f"{base_url}/capped", content=body, headers={"content-type": content_type}, timeout=30
    )

    assert response.status_code == 422
    assert "exceeds the limit" in response.json()["detail"]
    assert "handler" not in seen


_CRLF = "\r\n"


def _read_response_head(reader) -> tuple[bytes, dict[str, str]]:
    """Read one response's status line and headers from a raw socket reader."""
    status_line = reader.readline()
    headers: dict[str, str] = {}
    while (line := reader.readline()) not in (b"\r\n", b""):
        name, _, value = line.decode().partition(":")
        headers[name.strip().lower()] = value.strip()
    return status_line, headers


def test_refused_connection_stays_open_and_discards_the_rest_of_the_body(served) -> None:
    """The refusal must not close the connection under a client still sending: the server answers,
    reads and drops the rest of the declared body, then serves the next request on the same socket."""
    base_url, seen = served
    port = int(base_url.rsplit(":", 1)[1])
    body, content_type = _multipart()
    request_head = _CRLF.join(
        [
            "POST /capped HTTP/1.1",
            "Host: test",
            f"Content-Type: {content_type}",
            f"Content-Length: {len(body)}",
            "",
            "",
        ]
    )

    with socket.create_connection(("127.0.0.1", port), timeout=30) as conn:
        reader = conn.makefile("rb")
        # 1. Headers only: the gate refuses on the declared length before a byte of body is read.
        conn.sendall(request_head.encode())
        status_line, headers = _read_response_head(reader)
        reader.read(int(headers["content-length"]))
        assert b" 422 " in status_line
        assert headers.get("connection", "").lower() != "close"

        # 2. The client finishes its upload (the server discards it), then reuses the connection.
        conn.sendall(body)
        conn.sendall(_CRLF.join(["GET /capped HTTP/1.1", "Host: test", "", ""]).encode())
        follow_up, _ = _read_response_head(reader)
        assert b" 405 " in follow_up
    assert "handler" not in seen


def test_chunked_over_ceiling_body_gets_the_422(served) -> None:
    base_url, seen = served
    body, content_type = _multipart()

    def chunks() -> Iterator[bytes]:
        for start in range(0, len(body), 256 * 1024):
            yield body[start : start + 256 * 1024]

    response = httpx.post(
        f"{base_url}/capped", content=chunks(), headers={"content-type": content_type}, timeout=30
    )

    assert response.status_code == 422
    assert "exceeds the limit" in response.json()["detail"]
    assert "handler" not in seen
