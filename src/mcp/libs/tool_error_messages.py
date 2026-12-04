# ====== Code Summary ======
# ToolErrorMessages renders a failed SDK call into the message the calling LLM receives. It relays
# only what the DocForge API itself serves as a public error (the JSON `detail` of its error body),
# bounded in size and without a debug-mode traceback. Anything else — the HTML page of a proxy or gateway answering in the API's place, a
# JSON body without `detail`, the text of a transport exception (empty on a timeout) — becomes a fixed
# message, and the raw detail goes to the server log only: host names, proxy banners and TLS details
# never reach the model, and a huge body never costs it tokens. A structured detail (a dict or a
# list, e.g. a 503 ``provider_quota_exhausted`` with its ``resume_at``) is relayed as the same JSON
# the API served, so the model reads the codes and instants as a REST client would.

from __future__ import annotations

# ====== Standard Library Imports ======
import json
from typing import Any

# ====== Third-Party Library Imports ======
from docforge_sdk import APIConnectionError, APIStatusError, APITimeoutError
from loggerplusplus import LoggerClass
from pydantic import ValidationError

# Upper bound of any message relayed to the LLM, and of each echoed validation input.
MAX_MESSAGE_CHARS = 2000
_MAX_INPUT_CHARS = 200
# Upper bound of a raw body copied into the server log.
_MAX_LOGGED_BODY_CHARS = 2000
_TRUNCATION_MARK = "… [truncated]"
# The key of the API's debug-mode error detail that holds the stack trace.
_TRACEBACK_KEY = "traceback"


class ToolErrorMessages(LoggerClass):
    """Builds the bounded, public messages a tool raises for SDK and validation failures."""

    def status_error(self, exc: APIStatusError) -> str:
        """
        Render an API 4xx/5xx as its public `detail`, or a fixed message when there is none.

        Args:
            exc (APIStatusError): The SDK exception raised for the response.

        Returns:
            str: ``DocForge API error <status>: <detail>`` when the body is the API's JSON error
                envelope, else ``DocForge API error <status>`` plus a fixed explanation.
        """
        # 1. The API's own error envelope: relay its detail (a string, a structured dict or the
        #    422 per-field list), bounded.
        #    A debug-mode detail carries a traceback (file paths): it stays out of the message.
        body = exc.body
        if isinstance(body, dict) and "detail" in body:
            detail = body["detail"]
            if isinstance(detail, dict) and _TRACEBACK_KEY in detail:
                self.logger.warning(f"DocForge API error {exc.status_code} with a traceback detail")
                detail = {key: value for key, value in detail.items() if key != _TRACEBACK_KEY}
            if isinstance(detail, dict | list):
                detail = json.dumps(detail, ensure_ascii=False, default=str)
            return self._bounded(f"DocForge API error {exc.status_code}: {detail}")

        # 2. Anything else carries no DocForge error detail (an unexpected server error, or a
        #    proxy / gateway answering in the API's place): log it, serve a fixed message.
        self.logger.warning(
            f"DocForge API error {exc.status_code} with a non-DocForge body: "
            f"{self._truncated(repr(body), _MAX_LOGGED_BODY_CHARS)}"
        )
        return (
            f"DocForge API error {exc.status_code}: the response carried no DocForge error detail "
            "(an unexpected server error, or a proxy in front of the API); retry later."
        )

    def connection_error(self, exc: APIConnectionError) -> str:
        """
        Render a transport failure as a fixed message; the transport detail is logged only.

        Args:
            exc (APIConnectionError): The SDK exception raised when no response arrived.

        Returns:
            str: A fixed message telling a timeout apart from an unreachable API.
        """
        self.logger.warning(f"DocForge API call failed: {type(exc).__name__}: {exc!r}")
        if isinstance(exc, APITimeoutError):
            return "DocForge API timed out: no response within the client timeout; retry later."
        return "DocForge API unreachable: the connection failed; retry later."

    def validation_error(self, exc: ValidationError) -> str:
        """
        Render a pydantic `ValidationError` naming each offending field, each echoed value bounded.

        The error comes either from a tool building a typed SDK REQUEST model from the LLM's plain
        dict (e.g. `FieldSpec(**field)`), or — more rarely — from the SDK parsing a RESPONSE body it
        did not expect; the message says "argument or response field(s)" since it cannot tell.

        Args:
            exc (ValidationError): The validation failure.

        Returns:
            str: One line per invalid field (dotted location, message, value received), bounded.
        """
        lines = [
            f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']} "
            f"(got {self._truncated(repr(error.get('input')), _MAX_INPUT_CHARS)})"
            for error in exc.errors()
        ]
        return self._bounded("Invalid argument or response field(s):\n" + "\n".join(lines))

    @staticmethod
    def _bounded(message: str) -> str:
        """Cap a message relayed to the LLM at MAX_MESSAGE_CHARS."""
        return ToolErrorMessages._truncated(message, MAX_MESSAGE_CHARS)

    @staticmethod
    def _truncated(text: Any, limit: int) -> str:
        """Cut `text` to `limit` characters, marking the cut."""
        text = str(text)
        if len(text) <= limit:
            return text
        return text[: limit - len(_TRUNCATION_MARK)] + _TRUNCATION_MARK


__all__ = ["MAX_MESSAGE_CHARS", "ToolErrorMessages"]
