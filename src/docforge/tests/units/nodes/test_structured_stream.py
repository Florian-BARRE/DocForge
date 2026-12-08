# ====== Code Summary ======
# The streamed structured-output call (StructuredStream, used by structgen openai_compatible by
# default), against a scripted OpenAI-compatible server (httpx2.MockTransport, no network). A normal
# stream returns the with_structured_output raw shape, sends the same json_schema request plus
# stream=True, and keeps the response headers + usage — so the quota-aware call (mode=headers) still
# reads the provider's rate-limit headers from a streamed answer. An answer — or a streamed reasoning —
# that loops is stopped early (GenerationRepetitionError) before the server's stream is consumed; a
# stream ending on finish_reason=length is GenerationTruncatedError; a 5xx HTML page stays the openai
# error. stream=false is the explicit non-streamed fallback.

# ====== Standard Library Imports ======
import asyncio
import json
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import httpx2
import openai
import pytest
from langchain_openai import ChatOpenAI
from langchain_openai.chat_models.base import _convert_to_openai_response_format

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import QuotaAdmission, QuotaGate, QuotaMode, QuotaPolicy
from shared_libs.pipelines.nodes.openai_compat import (
    GenerationRepetitionError,
    GenerationTruncatedError,
    QuotaAwareCall,
    RepetitionGuard,
    StructuredStream,
)
from shared_libs.pipelines.nodes.structgen.base import StructGenConfig, StructGenConsumes
from shared_libs.pipelines.nodes.structgen.openai_compatible import core
from shared_libs.public_models import (
    FieldOrigin,
    FieldScope,
    FieldType,
    GenerationField,
    GenerationRequest,
    MetadataFieldSpec,
    OpenAICompatConfig,
)

URL = "https://provider.example.test/v1"
SCHEMA = {
    "type": "object",
    "title": "fields",
    "properties": {"topic": {"type": "string"}},
    "required": ["topic"],
    "additionalProperties": False,
}
HEADERS = {
    "x-ratelimit-limit-requests": "50",
    "x-ratelimit-remaining-requests": "12",
    "x-ratelimit-reset-requests": "30s",
}


def _chunk(content: str = "", *, reasoning: str = "", finish: str | None = None) -> bytes:
    delta: dict = {"content": content}
    if reasoning:
        delta["reasoning_content"] = reasoning
    body = {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(body)}\n\n".encode()


_USAGE = (
    "data: "
    + json.dumps(
        {
            "id": "c",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "m",
            "choices": [],
            "usage": {"prompt_tokens": 900, "completion_tokens": 12, "total_tokens": 912},
        }
    )
    + "\n\n"
).encode()
_DONE = b"data: [DONE]\n\n"


class Server:
    """Answers the chat route with a scripted SSE body; records requests and chunks served."""

    def __init__(self, chunks: list[bytes], status: int = 200, html: bool = False) -> None:
        self.chunks, self.status, self.html = chunks, status, html
        self.requests: list[dict] = []
        self.served = 0

    def model(self, **kwargs) -> ChatOpenAI:
        client = httpx2.AsyncClient(transport=httpx2.MockTransport(self.__answer))
        return ChatOpenAI(
            base_url=URL,
            api_key="sk-test",  # gitleaks:allow — a fake key
            model="org/model",
            max_retries=0,
            http_async_client=client,
            **kwargs,
        )

    async def __stream(self):
        for chunk in self.chunks:
            self.served += 1
            yield chunk

    def __answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        if self.html:
            return httpx2.Response(
                self.status, headers={"content-type": "text/html"}, content=b"<html>502</html>"
            )
        headers = {"content-type": "text/event-stream", **HEADERS}
        return httpx2.Response(self.status, headers=headers, content=self.__stream())


def _stream(min_chars: int = 200) -> StructuredStream:
    return StructuredStream(lambda label: RepetitionGuard(min_chars=min_chars, label=label))


def _run(server: Server, **model_kwargs) -> dict:
    model = server.model(**model_kwargs)
    return asyncio.run(_stream().run(model, "system", "text", SCHEMA))


def test_a_normal_stream_returns_the_structured_raw_shape() -> None:
    server = Server(
        [_chunk('{"to'), _chunk('pic": "audit"}'), _chunk(finish="stop"), _USAGE, _DONE]
    )

    result = _run(server, temperature=0.0, max_tokens=512, seed=7)

    assert result["parsed"] == {"topic": "audit"}
    assert result["raw"].usage_metadata["input_tokens"] == 900
    sent = server.requests[0]
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    assert (sent["max_tokens"], sent["seed"], sent["temperature"]) == (512, 7, 0.0)
    # The same response format the non-streamed with_structured_output call sends.
    assert sent["response_format"] == _convert_to_openai_response_format(SCHEMA)


def test_quota_headers_mode_still_reads_the_rate_limits_from_a_stream() -> None:
    """mode=headers: the gate observes the streamed answer's rate-limit headers and its usage."""

    class Gate(QuotaGate):
        def __init__(self) -> None:
            self.observed: list = []

        async def admit(self, key, estimate_tokens, *, hold_seconds=None) -> QuotaAdmission:
            return QuotaAdmission.granted(key, estimate_tokens, "r1")

        async def observe(self, admission, headers, usage) -> None:
            self.observed.append((headers, usage))

        async def release(self, admission) -> None:
            return None

    server = Server([_chunk('{"topic": "x"}', finish="stop"), _USAGE, _DONE])
    model = server.model()
    gate = Gate()
    call = QuotaAwareCall(
        QuotaPolicy(mode=QuotaMode.HEADERS),
        base_url=URL,
        api_key="sk-test",  # gitleaks:allow — a fake key
        model="org/model",
        timeout_seconds=60.0,
        label="structgen 'test'",
        gate=gate,
        clock=lambda: datetime(2026, 12, 8, tzinfo=UTC),
    )

    result = asyncio.run(call.run(lambda: _stream().run(model, "s", "t", SCHEMA), 100))

    assert result["parsed"] == {"topic": "x"}
    headers, usage = gate.observed[0]
    assert headers.requests is not None and headers.requests.remaining == 12
    assert (usage.prompt_tokens, usage.completion_tokens) == (900, 12)


def test_a_looping_answer_is_stopped_before_the_stream_ends() -> None:
    row = '{"cell": "12.5"}, '
    server = Server(
        [_chunk('{"topic": "')] + [_chunk(row)] * 400 + [_chunk(finish="length"), _DONE]
    )

    with pytest.raises(GenerationRepetitionError, match="answer repeated a 18-character span"):
        _run(server)

    assert server.served < 50  # stopped early: most of the 400 looping chunks were never pulled


def test_a_looping_reasoning_is_stopped_too() -> None:
    thought = "Let me check the table again. "
    server = Server([_chunk(reasoning=thought)] * 300 + [_chunk('{"topic": "x"}'), _DONE])

    with pytest.raises(GenerationRepetitionError, match="reasoning"):
        _run(server)


def test_an_answer_cut_at_max_tokens_is_a_named_truncation() -> None:
    server = Server([_chunk('{"topic": "an unfinished'), _chunk(finish="length"), _DONE])

    with pytest.raises(GenerationTruncatedError, match="max_tokens=64"):
        _run(server, max_tokens=64)


def test_a_5xx_html_page_stays_the_providers_error() -> None:
    server = Server([], status=502, html=True)

    with pytest.raises(openai.InternalServerError):
        _run(server)


def test_streaming_is_on_by_default_and_can_be_turned_off() -> None:
    assert StructGenConfig().stream is True
    assert StructGenConfig().repetition_min_chars == 4000
    assert StructGenConfig(stream=False).stream is False


def test_the_node_streams_by_default_and_keeps_the_values_and_usage(monkeypatch) -> None:
    """structgen openai_compatible (stream on by default): coerced values and billed usage."""

    server = Server([_chunk('{"year": 2024}', finish="stop"), _USAGE, _DONE])
    monkeypatch.setattr(core.OpenAICompatHelpers, "chat", lambda *a, **k: server.model())
    spec = MetadataFieldSpec(
        field_name="year",
        field_type=FieldType.INTEGER,
        origin=FieldOrigin.GENERATED,
        scope=FieldScope.CHUNK,
    )
    request = GenerationRequest(
        request_id="r0",
        chunk_id="d#c0",
        system_prompt="Extract.",
        text="Published in 2024.",
        fields=[GenerationField(spec=spec, instruction="Fill year.")],
        endpoint=OpenAICompatConfig(base_url=URL, model="org/model"),
        temperature=0.0,
        max_tokens=64,
    )
    node = core.StructGenOpenAICompatibleNode(id="s", config=StructGenConfig())

    out = asyncio.run(node.run(StructGenConsumes(request=request)))

    assert out.values.values == {"year": 2024}
    assert (out._usage.prompt_tokens, out._usage.completion_tokens) == (900, 12)
    assert server.requests[0]["stream"] is True
