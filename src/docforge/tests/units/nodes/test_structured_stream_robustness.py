# ====== Code Summary ======
# The streamed structured call under a slow, flaky or cancelled provider, and its repetition guard on
# legitimate answers. Against a scripted OpenAI-compatible SSE server (httpx2.MockTransport, real time):
# the endpoint's timeout bounds the WHOLE streamed answer (OpenAITimeoutError, as the non-streamed
# call), a connection broken mid-stream is retried up to max_retries (never a loop), the stream is
# closed when the call is cancelled, and the default guard lets lists of identical values through.

# ====== Standard Library Imports ======
import asyncio
import json
import time

# ====== Third-Party Library Imports ======
import httpx2
import pytest
from langchain_openai import ChatOpenAI
from langchain_openai.chat_models.base import OpenAIConnectionError, OpenAITimeoutError

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.openai_compat import (
    GenerationRepetitionError,
    RepetitionGuard,
    StructuredStream,
)

URL = "https://provider.example.test/v1"
SCHEMA = {
    "type": "object",
    "title": "fields",
    "properties": {"topic": {"type": "string"}},
    "required": ["topic"],
    "additionalProperties": False,
}


def _chunk(content: str = "", finish: str | None = None) -> bytes:
    body = {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
        "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish}],
    }
    return f"data: {json.dumps(body)}\n\n".encode()


class Server:
    """Answers each chat request with the next scripted stream (a list of chunks / actions)."""

    def __init__(self, *scripts: list) -> None:
        self.scripts = list(scripts)
        self.requests = 0
        self.closed = 0

    def model(self, **kwargs) -> ChatOpenAI:
        client = httpx2.AsyncClient(transport=httpx2.MockTransport(self.__answer))
        options = {"max_retries": 0, **kwargs}
        return ChatOpenAI(
            base_url=URL, api_key="sk-test", model="org/model", http_async_client=client, **options
        )  # gitleaks:allow — a fake key

    async def __body(self, script: list):
        try:
            for step in script:
                if isinstance(step, float):
                    await asyncio.sleep(step)
                elif isinstance(step, Exception):
                    raise step
                else:
                    yield step
        finally:
            self.closed += 1

    def __answer(self, request: httpx2.Request) -> httpx2.Response:
        script = self.scripts[min(self.requests, len(self.scripts) - 1)]
        self.requests += 1
        headers = {"content-type": "text/event-stream"}
        return httpx2.Response(200, headers=headers, content=self.__body(script))


def _run(model: ChatOpenAI, min_chars: int = 4000):
    stream = StructuredStream(lambda label: RepetitionGuard(min_chars=min_chars, label=label))
    return stream.run(model, "system", "text", SCHEMA)


# ───── 1. The endpoint's timeout bounds the whole streamed answer ─────


def test_a_slow_stream_is_cut_at_the_endpoint_timeout() -> None:
    """12 chunks 0.4 s apart, timeout 1 s: OpenAITimeoutError after about 1 s, not 5 s."""
    slow = [x for _ in range(12) for x in (0.4, _chunk('{"t'))]
    server = Server(slow)
    started = time.monotonic()

    with pytest.raises(OpenAITimeoutError):
        asyncio.run(_run(server.model(timeout=1.0)))

    assert time.monotonic() - started < 2.5
    assert server.closed == 1


# ───── 2. A failure in the middle of the stream is retried like the non-streamed call ─────


def test_a_connection_broken_mid_stream_is_retried() -> None:
    broken = [_chunk('{"topic": '), httpx2.ReadError("connection reset")]
    whole = [_chunk('{"topic": "audit"}', finish="stop"), b"data: [DONE]\n\n"]
    server = Server(broken, whole)

    result = asyncio.run(_run(server.model(max_retries=1)))

    assert result["parsed"] == {"topic": "audit"}
    assert server.requests == 2


def test_without_retries_left_it_is_the_non_streamed_calls_connection_error() -> None:
    server = Server([_chunk('{"topic": '), httpx2.ReadError("connection reset")])

    with pytest.raises(OpenAIConnectionError):
        asyncio.run(_run(server.model(max_retries=0)))


def test_a_timed_out_attempt_is_retried() -> None:
    stalled = [_chunk('{"topic": '), 3.0, _chunk('"x"}', finish="stop")]
    whole = [_chunk('{"topic": "audit"}', finish="stop"), b"data: [DONE]\n\n"]
    server = Server(stalled, whole)

    result = asyncio.run(_run(server.model(timeout=0.5, max_retries=1)))

    assert result["parsed"] == {"topic": "audit"} and server.requests == 2


def test_a_loop_is_never_retried() -> None:
    loop = [_chunk('{"topic": "')] + [_chunk("the same span again, ")] * 400
    server = Server(loop)

    with pytest.raises(GenerationRepetitionError):
        asyncio.run(_run(server.model(max_retries=2), min_chars=800))

    assert server.requests == 1


# ───── 3. The stream is closed when the call is cancelled ─────


def test_a_cancelled_call_closes_the_stream() -> None:
    server = Server([_chunk('{"topic": '), 30.0, _chunk('"x"}', finish="stop")])

    async def cancel_it() -> None:
        task = asyncio.create_task(_run(server.model(timeout=60.0)))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_it())

    assert server.closed == 1


# ───── 4. The default guard lets legitimate repeated values through, and stops a loop ─────


def _feed(text: str, piece: int = 7) -> None:
    guard = RepetitionGuard()  # the defaults the step ships with
    for start in range(0, len(text), piece):
        guard.feed(text[start : start + piece])


@pytest.mark.parametrize(
    "answer",
    [
        {"keywords": ["N/A"] * 200},
        {"values": [0] * 400},
        {"values": ["0.00"] * 150},
        {"rows": [{"a": "", "b": "", "c": "", "d": ""} for _ in range(60)]},
        {"rows": [{"id": i, "label": f"row {i}", "value": i * 1.5} for i in range(200)]},
        {
            "table": "\n".join(
                "| " + " | ".join(f"c{i}" for i in range(40)) + " |" for _ in range(3)
            )
        },
        {"bullets": [f"- point {i}: something different" for i in range(80)]},
        {"a": "x" * 0 + "lorem ipsum " * 40, "b": "lorem ipsum " * 40},
    ],
    ids=[
        "na-x200",
        "zeros-x400",
        "0.00-x150",
        "blank-rows-x60",
        "distinct-rows",
        "md-table",
        "bullets",
        "two-identical-fields",
    ],
)
def test_legitimate_repeated_values_do_not_trip(answer) -> None:
    _feed(json.dumps(answer))


def test_a_16k_token_loop_trips_in_its_first_tenth() -> None:
    """The reported loop: a row repeated until 16,384 tokens (about 60,000 characters)."""
    row = '{"cell": "12.5", "unit": "kEUR", "year": "2025"}, '
    loop = '{"rows": [' + row * 1200
    guard, fed = RepetitionGuard(), 0

    with pytest.raises(GenerationRepetitionError):
        for start in range(0, len(loop), 7):
            fed = start
            guard.feed(loop[start : start + 7])

    assert fed < len(loop) / 10
