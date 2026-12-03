# ====== Code Summary ======
# BodyLimitMiddleware — a pure ASGI gate that holds a capped route's request body to its ceiling
# while it is being RECEIVED, before FastAPI's multipart parser spools it to disk. It refuses a body
# whose declared Content-Length is already over the ceiling without reading a byte, and counts the
# bytes of every other one (a chunked upload has no Content-Length) as they arrive, aborting the
# instant the count crosses the ceiling. The refusal carries the rule's status (413, or the 422 the
# route's own size check has always answered). Routes without a rule pass through untouched.

# ====== Third-Party Library Imports ======
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from loggerplusplus import loggerplusplus
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# ====== Local Project Imports ======
from ..logsafe import LogSafeHelpers
from .rules import BodyLimitRule, BodyLimitRules


class RequestBodyTooLarge(HTTPException):
    """
    The request body crossed its route's ceiling while it was being received.

    An ``HTTPException`` on purpose: raised from the receive channel while FastAPI parses the body,
    it is re-raised by FastAPI's body reader and answered by the exception handler as a plain
    ``detail`` error with the rule's status.
    """

    def __init__(self, rule: BodyLimitRule) -> None:
        """
        Build the refusal of a body over the rule's ceiling.

        Args:
            rule (BodyLimitRule): The route's ceiling and refusal status.
        """
        # 1. The public message names the ceiling only — never the route internals.
        super().__init__(
            status_code=rule.status_code,
            detail=f"Request body exceeds the limit (> {rule.max_bytes} bytes).",
        )
        self.max_bytes = rule.max_bytes


class BodyLimitMiddleware:
    """Pure ASGI middleware capping the request body of the routes its rules name."""

    logger = loggerplusplus.bind(identifier="BodyLimitMiddleware")

    def __init__(self, app: ASGIApp, rules: BodyLimitRules) -> None:
        """
        Wrap the downstream ASGI application.

        Args:
            app (ASGIApp): The next ASGI application in the stack.
            rules (BodyLimitRules): The capped routes and their ceilings.
        """
        # 1. Hold the wrapped app and the rules (fixed for the app's lifetime).
        self.app = app
        self._rules = rules

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """
        Refuse or count the body of a capped route, then delegate.

        Args:
            scope (Scope): The ASGI connection scope.
            receive (Receive): The ASGI receive channel.
            send (Send): The ASGI send channel.
        """
        # 1. Non-HTTP scopes and uncapped routes → transparent passthrough.
        rule = (
            self._rules.rule_for(scope["method"], scope["path"])
            if scope["type"] == "http"
            else None
        )
        if rule is None:
            await self.app(scope, receive, send)
            return
        limit = rule.max_bytes
        # The path is client-controlled: sanitized before it reaches a log line.
        route = f"{scope['method']} {LogSafeHelpers.sanitize(scope['path'])}"

        # 2. A declared body already over the ceiling is refused before a single byte is read.
        declared = self._declared_length(scope)
        if declared is not None and declared > limit:
            self.logger.warning(f"Refused {route}: declared body {declared} > {limit} bytes")
            await self._refuse(scope, receive, send, RequestBodyTooLarge(rule))
            return

        # 3. Count the body as it arrives; the instant it crosses the ceiling the receive channel
        #    raises, so the parser stops and nothing past the ceiling is spooled.
        received = 0
        started = False

        async def capped_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise RequestBodyTooLarge(rule)
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        # 4. FastAPI answers a crossing raised under its body parser itself; a crossing
        #    raised under an outer reader (the idempotency body buffer) reaches here, and is answered
        #    here while no response has started yet.
        try:
            await self.app(scope, capped_receive, tracking_send)
        except RequestBodyTooLarge as exc:
            self.logger.warning(f"Refused {route}: body crossed {limit} bytes mid-stream")
            if started:
                raise
            await self._refuse(scope, receive, send, exc)

    @staticmethod
    def _declared_length(scope: Scope) -> int | None:
        """
        Read the request's declared Content-Length, or None when absent or unparseable.

        Args:
            scope (Scope): The ASGI connection scope.

        Returns:
            int | None: The declared body size, or None (the streaming count still applies).
        """
        # 1. A missing or malformed header is not fatal: the byte count enforces the ceiling anyway.
        for name, value in scope.get("headers", []):
            if name.lower() == b"content-length":
                try:
                    return int(value)
                except ValueError:
                    return None
        return None

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, exc: RequestBodyTooLarge) -> None:
        """
        Send the refusal in the ``detail`` shape the API's other errors use, keeping the connection.

        Args:
            scope (Scope): The ASGI connection scope.
            receive (Receive): The ASGI receive channel.
            send (Send): The ASGI send channel.
            exc (RequestBodyTooLarge): The refusal to answer.
        """
        # 1. No ``Connection: close``: a client that writes its whole body before reading the answer
        #    (httpx, the SDK) would get a connection reset instead of the refusal. The server reads
        #    and DISCARDS the rest of the body once the response is complete — nothing reaches the
        #    app, the parser or the disk; the bandwidth itself is the reverse proxy's concern.
        response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        await response(scope, receive, send)


__all__ = ["BodyLimitMiddleware", "RequestBodyTooLarge"]
