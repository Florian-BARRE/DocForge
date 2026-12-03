# ====== Code Summary ======
# IdempotencyReplay — the answer to a duplicate request whose key already has a record: replay the
# cached response (the ORIGINAL status, body and content-type + an ``Idempotency-Replayed: true``
# marker), or reject it (409 while the original is still in progress, 422 when the key is reused with
# another body). Only those three response fields are persisted, so other headers the original handler
# set are NOT restored on a replay (a known fidelity limit).

# ====== Standard Library Imports ======
from __future__ import annotations

# ====== Third-Party Library Imports ======
from fastapi.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import IdempotencyRecord
from shared_libs.services.db.postgresql.tables import IdempotencyState

# The marker stamped on a replayed response.
_REPLAYED_HEADER = "Idempotency-Replayed"


class IdempotencyReplay:
    """Static-only: replay or reject a duplicate idempotent request."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("IdempotencyReplay is a static-only class and cannot be instantiated.")

    @classmethod
    async def replay_or_reject(
        cls,
        scope: Scope,
        receive: Receive,
        send: Send,
        record: IdempotencyRecord | None,
        fingerprint: str,
    ) -> None:
        """
        Given an existing record, replay its cached response or reject the duplicate (409 / 422).

        Args:
            scope (Scope): The ASGI connection scope.
            receive (Receive): The replay receive channel.
            send (Send): The ASGI send channel.
            record (IdempotencyRecord | None): The existing record (None if it vanished mid-race →
                treated as still in progress → 409).
            fingerprint (str): sha256 hex of THIS request's body (compared to the stored one).
        """
        # 1. A vanished record (deleted between the failed insert and the read) or a still-running one
        #    → the operation is in flight; the client should retry later.
        if record is None or record.state != IdempotencyState.completed:
            await cls.reject(
                scope, receive, send, 409, "A request with this key is still in progress."
            )
            return

        # 2. Completed but with a DIFFERENT body → the key was reused for another request (client bug).
        if record.request_fingerprint != fingerprint:
            await cls.reject(
                scope, receive, send, 422, "Idempotency-Key reused with a different request body."
            )
            return

        # 3. Completed with the SAME body → replay the cached outcome: the ORIGINAL status, body and
        #    content-type, plus the replay marker. Only those three fields are persisted, so other
        #    headers the original handler set are NOT restored (a known fidelity limit — see the
        #    module docstring); the status, body and content-type are byte-exact.
        response = Response(
            content=record.response_body or b"",
            status_code=record.response_status or 200,
            media_type=record.response_media_type,
            headers={_REPLAYED_HEADER: "true"},
        )
        await response(scope, receive, send)

    @staticmethod
    async def reject(
        scope: Scope, receive: Receive, send: Send, status_code: int, detail: str
    ) -> None:
        """
        Send a JSON error for a duplicate that cannot be replayed (409 in-progress / 422 body reuse).

        Args:
            scope (Scope): The ASGI connection scope.
            receive (Receive): The replay receive channel.
            send (Send): The ASGI send channel.
            status_code (int): The rejection status (409 or 422).
            detail (str): The human-readable reason (mirrors the app's ``detail`` error shape).
        """
        # 1. A JSON body matching the shape the auth/rate-limit gates return.
        response = JSONResponse({"detail": detail}, status_code=status_code)
        await response(scope, receive, send)


__all__ = ["IdempotencyReplay"]
