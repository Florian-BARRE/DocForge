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
import json
from collections.abc import Callable
from typing import Any

# ====== Third-Party Library Imports ======
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_function
from loggerplusplus import LoggerClass

# ====== Local Project Imports ======
from .repetition_guard import GenerationTruncatedError, RepetitionGuard

# The delta fields OpenAI-compatible servers stream a model's reasoning under (vLLM, DeepSeek-style).
_REASONING_FIELDS = ("reasoning_content", "reasoning")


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

        Args:
            model (Any): The pooled ChatOpenAI (its openai client, model, temperature, max_tokens,
                seed are used as configured).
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
            openai.APIError: Any provider error, unchanged (the caller classifies it).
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
        raw = await model.root_async_client.chat.completions.with_raw_response.create(**request)
        headers = dict(raw.headers)
        stream = raw.parse()

        # 2. Read the stream through the guards; a loop closes it at once (no more tokens paid).
        answer_guard, reasoning_guard = (
            self._guard_factory("answer"),
            self._guard_factory("reasoning"),
        )
        content: list[str] = []
        finish_reason: str | None = None
        usage: Any = None
        try:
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
        except Exception:
            await stream.close()
            raise

        # 3. An answer cut at the token limit is a named failure, never a half-parsed value.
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
