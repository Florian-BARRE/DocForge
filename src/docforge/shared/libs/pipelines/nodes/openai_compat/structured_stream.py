# ====== Code Summary ======
# StructuredStream — one structured-output (json_schema) chat call, STREAMED, so a looping answer is
# stopped early. It sends exactly the request a non-streamed ``with_structured_output`` call sends
# (the same json_schema response format, model, temperature, max_tokens, seed) plus ``stream=True``,
# through the pooled ChatOpenAI's own openai client (its base URL, key, timeout and retries). Every
# streamed piece of the answer — and of the reasoning a reasoning model streams first, which LangChain
# would drop — goes through a RepetitionGuard: a loop raises GenerationRepetitionError and closes the
# stream. A stream that ends on ``finish_reason=length`` raises GenerationTruncatedError. It returns
# the ``{"raw": AIMessage, "parsed": dict}`` shape of ``with_structured_output(include_raw=True)``,
# the raw message carrying the response headers and the token usage, so the quota-aware call reads
# the provider's rate-limit headers exactly as before.

# ====== Standard Library Imports ======
import asyncio
import json
from collections.abc import Callable
from typing import Any

# ====== Third-Party Library Imports ======
import httpx2
import openai
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_function
from loggerplusplus import LoggerClass

# ====== Local Project Imports ======
from .repetition_guard import GenerationTruncatedError, RepetitionGuard
from .stream_errors import StreamErrors

# The delta fields OpenAI-compatible servers stream a model's reasoning under (vLLM, DeepSeek-style).
_REASONING_FIELDS = ("reasoning_content", "reasoning")
# The failures an attempt is retried after, all once the answer started (the openai SDK already
# retries the request itself — a 5xx, a 429, a timeout or a refused connection before the answer):
# the attempt's whole-answer timeout, and a dropped or broken connection read mid-stream.
_RETRY_BASE_SECONDS = 0.5
_RETRY_MAX_SECONDS = 8.0


class _AttemptTimeout(Exception):
    """One streamed attempt outran the endpoint's timeout (retried, then an OpenAITimeoutError)."""

    def __init__(self, request: httpx2.Request) -> None:
        super().__init__("the streamed answer outran the endpoint's timeout")
        self.request = request


_TRANSIENT = (_AttemptTimeout, httpx2.TransportError)


class StructuredStream(LoggerClass):
    """Runs one streamed json_schema chat call with a repetition guard on answer and reasoning."""

    def __init__(self, guard_factory: Callable[[str], RepetitionGuard]) -> None:
        """
        Args:
            guard_factory (Callable[[str], RepetitionGuard]): Builds a fresh guard for one stream
                (called with ``"answer"`` and ``"reasoning"``).
        """
        LoggerClass.__init__(self)
        self._guard_factory = guard_factory

    @staticmethod
    def response_format(schema: dict[str, Any]) -> dict[str, Any]:
        """The json_schema response format ``with_structured_output(schema)`` sends for a dict schema."""
        function = convert_to_openai_function(schema, strict=False)
        function["schema"] = function.pop("parameters")
        return {"type": "json_schema", "json_schema": function}

    async def run(
        self, model: Any, system_prompt: str, text: str, schema: dict[str, Any]
    ) -> dict[str, Any]:
        """
        Stream one structured-output call and return it in ``with_structured_output`` raw shape.

        Each attempt is bounded as a whole by the endpoint's timeout (``model.request_timeout``), as
        the non-streamed call is, and an attempt that fails on a transient error once the answer
        started (a timeout, a dropped or broken connection) is retried up to ``model.max_retries``
        times, as the non-streamed call was retried by the SDK. A loop or a truncation is never
        retried. Provider errors reach the caller as the classes the non-streamed LangChain call
        raises (``OpenAITimeoutError``, ``OpenAIAPIError``…), so they are counted the same way.

        Args:
            model (Any): The pooled ChatOpenAI (its openai client, model, temperature, max_tokens,
                seed, request_timeout and max_retries are used as configured).
            system_prompt (str): The system message.
            text (str): The user message (the text to extract from).
            schema (dict[str, Any]): The JSON object schema the answer must follow.

        Returns:
            dict[str, Any]: ``{"raw": AIMessage(content, response_metadata={"headers",
                "finish_reason"}, usage_metadata), "parsed": dict}``.

        Raises:
            GenerationRepetitionError: The answer or the reasoning kept repeating (stream closed).
            GenerationTruncatedError: The answer stopped at the output-token limit.
            json.JSONDecodeError: The finished answer is not JSON.
            openai.APIError: Any provider error, as LangChain's non-streamed call raises it.
        """
        # 1. The same request as the non-streamed structured call, streamed with its usage.
        request: dict[str, Any] = {
            "model": model.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text},
            ],
            "response_format": self.response_format(schema),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        for name in ("temperature", "max_tokens", "seed"):
            value = getattr(model, name, None)
            if value is not None:
                request[name] = value
        timeout = self.__seconds(getattr(model, "request_timeout", None))
        retries = max(int(getattr(model, "max_retries", 0) or 0), 0)

        # 2. One bounded attempt, retried on a transient failure (never on a loop or a truncation).
        for attempt in range(retries + 1):
            try:
                return await self.__bounded_attempt(model, request, timeout)
            except _TRANSIENT as error:
                if attempt == retries:
                    if isinstance(error, _AttemptTimeout):
                        StreamErrors.timeout(error.request, error)
                    StreamErrors.reraise(error)
                delay = min(_RETRY_BASE_SECONDS * 2**attempt, _RETRY_MAX_SECONDS)
                self.logger.info(
                    f"structured stream attempt {attempt + 1} failed ({type(error).__name__}); "
                    f"retrying in {delay:g}s ({retries - attempt} left)"
                )
                await asyncio.sleep(delay)
            except openai.APIError as error:
                StreamErrors.reraise(error)
        raise AssertionError("unreachable: the last attempt returns or raises")

    async def __bounded_attempt(
        self, model: Any, request: dict[str, Any], timeout: float | None
    ) -> dict[str, Any]:
        """One attempt under the endpoint's whole-attempt timeout (None = unbounded, as configured)."""
        try:
            async with asyncio.timeout(timeout):
                return await self.__attempt(model, request)
        except TimeoutError as error:
            url = f"{model.root_async_client.base_url}chat/completions"
            raise _AttemptTimeout(httpx2.Request("POST", url)) from error

    async def __attempt(self, model: Any, request: dict[str, Any]) -> dict[str, Any]:
        """Send the request and read the whole stream through the guards; always close the stream."""
        raw = await model.root_async_client.chat.completions.with_raw_response.create(**request)
        headers = dict(raw.headers)
        stream = raw.parse()
        answer_guard = self._guard_factory("answer")
        reasoning_guard = self._guard_factory("reasoning")
        content: list[str] = []
        finish_reason: str | None = None
        usage: Any = None
        try:
            # A loop raises out of the guard: the finally closes the stream at once (no more tokens
            # paid), as it does on a cancel (a cancelled job, the attempt's timeout).
            async for chunk in stream:
                usage = getattr(chunk, "usage", None) or usage
                for choice in chunk.choices:
                    delta = choice.delta
                    extra = getattr(delta, "model_extra", None) or {}
                    for field_name in _REASONING_FIELDS:
                        reasoning_guard.feed(extra.get(field_name) or "")
                    piece = delta.content or ""
                    answer_guard.feed(piece)
                    content.append(piece)
                    finish_reason = choice.finish_reason or finish_reason
        finally:
            await asyncio.shield(stream.close())

        # An answer cut at the token limit is a named failure, never a half-parsed value.
        answer = "".join(content)
        if finish_reason == "length":
            raise GenerationTruncatedError(
                f"the model's answer reached max_tokens={request.get('max_tokens')} unfinished "
                f"({len(answer)} characters)"
            )
        message = AIMessage(
            content=answer,
            response_metadata={"headers": headers, "finish_reason": finish_reason},
            usage_metadata=self.__usage(usage),
        )
        return {"raw": message, "parsed": json.loads(answer)}

    @staticmethod
    def __seconds(timeout: Any) -> float | None:
        """The whole-attempt bound from the client's timeout (a number, an httpx Timeout, or None)."""
        if isinstance(timeout, int | float):
            return float(timeout) if timeout > 0 else None
        read = getattr(timeout, "read", None)
        return float(read) if isinstance(read, int | float) and read > 0 else None

    @staticmethod
    def __usage(usage: Any) -> Any:
        """The stream's final usage as LangChain usage metadata (None when not reported)."""
        if usage is None:
            return None
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        return {
            "input_tokens": prompt,
            "output_tokens": completion,
            "total_tokens": prompt + completion,
        }


__all__ = ["StructuredStream"]
