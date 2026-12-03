# ====== Code Summary ======
# IdempotencyMiddleware — a pure ASGI middleware giving DocForge Stripe-style idempotency on the small
# set of eligible mutating JSON endpoints. When IDEMPOTENCY_ENABLED and a mutating request to an
# eligible route carries an ``Idempotency-Key`` header, it: (1) fingerprints the body, (2) INSERTs an
# in-progress guard row scoped by actor, method and CONCRETE path (so one key used on two collections
# names two operations; the UNIQUE constraint is the concurrency guard), (3a) if it WON the insert,
# runs the handler once while a heartbeat renews the guard's claim clock (a slow handler is never
# taken for a crashed one), buffers the response, and — only for a definitive (< 500) outcome —
# caches it so retries replay it (a 5xx/exception drops the row so a retry re-runs); caching and
# dropping only act while this request still owns the guard, (3b) if the row already
# existed, replays the cached response (same key+body → the ORIGINAL cached status + body + content-type
# + an ``Idempotency-Replayed: true`` marker), or rejects a body mismatch (422) or an in-flight
# duplicate (409). NOTE: the replay restores the status, body and content-type only — other headers the
# handler set are NOT persisted today, so they are absent on a replay. Everything else is a transparent
# passthrough. It is wired INNER to Auth+RateLimit (needs the principal; replays still cost budget) and
# OUTER to Audit (a replay does no new work → it is NOT re-audited; the operation was audited on its
# one real execution). The record operations and their failure policy live in IdempotencyRecordStore,
# the replay/reject answers in IdempotencyReplay.

# ====== Standard Library Imports ======
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import NamedTuple

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus
from starlette.types import ASGIApp, Receive, Scope, Send

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import IdempotencyRecord
from shared_libs.services.db.postgresql.tables import IdempotencyKey, IdempotencyState

# ====== Local Project Imports ======
from ..metrics import SCOPE_ROUTE_TEMPLATE
from .actor import IdempotencyActorScope
from .eligibility import IdempotencyEligibility
from .heartbeat import IdempotencyHeartbeat
from .record_store import IdempotencyRecordStore
from .replay import IdempotencyReplay
from .request_buffer import IdempotencyRequestBuffer
from .response_buffer import IdempotencyResponseBuffer
from .settings import IdempotencySettings

logger = loggerplusplus.bind(identifier="Idempotency")

# Only these verbs mutate state; a read never carries an idempotency guard.
_MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# The client-supplied header carrying the key.
_KEY_HEADER = b"idempotency-key"

# Responses at or above this status are transient (server-side) → never cached (a retry must re-run).
_SERVER_ERROR_FLOOR = 500

# The store's ``path`` column width, read from the table: a longer concrete path cannot be a record's
# scope.
_MAX_PATH_CHARS: int = IdempotencyKey.__table__.c.path.type.length


class _RecordId(NamedTuple):
    """The identity of one idempotency record: who, which operation, on which resource, which key."""

    actor_scope: str
    method: str
    path: str
    key: str


class IdempotencyMiddleware:
    """Pure ASGI middleware providing Idempotency-Key dedup on eligible mutating endpoints."""

    def __init__(self, app: ASGIApp, settings: IdempotencySettings) -> None:
        """
        Wrap the downstream ASGI application.

        Args:
            app (ASGIApp): The next ASGI application in the stack.
            settings (IdempotencySettings): The injected, frozen idempotency configuration.
        """
        # 1. Hold the wrapped app + settings; the store lives in Postgres via the idempotency façade.
        self.app = app
        self._settings = settings
        self._store = IdempotencyRecordStore(settings)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """
        Apply idempotency to an eligible keyed request, else delegate untouched.

        Args:
            scope (Scope): The ASGI connection scope.
            receive (Receive): The ASGI receive channel.
            send (Send): The ASGI send channel.
        """
        # 1. Cheap passthrough gates: non-HTTP, feature off, or a non-mutating verb.
        if scope["type"] != "http" or not self._settings.enabled:
            await self.app(scope, receive, send)
            return
        if scope["method"] not in _MUTATING_METHODS:
            await self.app(scope, receive, send)
            return

        # 2. No key header → transparent passthrough (idempotency is strictly opt-in per request).
        key = self._header(scope, _KEY_HEADER)
        if key is None:
            await self.app(scope, receive, send)
            return

        # 3. Only the explicit allow-list is guarded; anything else passes through with its raw body.
        template = IdempotencyEligibility.match(scope["method"], scope["path"])
        if template is None:
            await self.app(scope, receive, send)
            return

        # 3b. Hand the resolved template to the OUTER metrics middleware via the shared scope, so a
        #     replay/reject that short-circuits BEFORE routing is still attributed to its real endpoint
        #     (the router never sets scope["route"] on a short-circuit). Harmless on the execute path,
        #     where the router sets the real route and the metrics middleware prefers it.
        scope[SCOPE_ROUTE_TEMPLATE] = template

        # 3c. The record is scoped by the CONCRETE path; one too long for the store cannot be a real
        #     resource (ids are short), so it streams through and the route rejects it.
        if len(scope["path"]) > _MAX_PATH_CHARS:
            logger.warning(
                f"Request path over {_MAX_PATH_CHARS} chars on {scope['method']} {template}; "
                f"skipping idempotency (passthrough)."
            )
            await self.app(scope, receive, send)
            return

        # 4. Buffer the body to fingerprint it (and to re-feed the handler). An over-cap body skips
        #    idempotency entirely — the already-read + remaining bytes stream through, never buffered.
        buffer = await IdempotencyRequestBuffer.read(receive, self._settings.max_body_bytes)
        replay_receive = buffer.replay_receive(receive)
        if buffer.over_cap:
            logger.warning(
                f"Request body over the idempotency cap "
                f"({self._settings.max_body_bytes}B) on {scope['method']} {template}; "
                f"skipping idempotency (passthrough)."
            )
            await self.app(scope, replay_receive, send)
            return

        # 5. Guard-insert then dispatch on the outcome (won the race vs replay/conflict).
        await self._guard(scope, replay_receive, send, template, key, buffer.fingerprint)

    async def _guard(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        template: str,
        key: str,
        fingerprint: str,
    ) -> None:
        """
        Run the guard INSERT and either execute the handler once or replay/reject the duplicate.

        Args:
            scope (Scope): The ASGI connection scope.
            receive (Receive): The replay receive channel (re-feeds the buffered body).
            send (Send): The ASGI send channel.
            template (str): The matched route TEMPLATE (for logs; the record uses the concrete path).
            key (str): The client-supplied idempotency key.
            fingerprint (str): sha256 hex of the request body.
        """
        # 1. Resolve the never-null actor scope; the record is scoped by the CONCRETE path, so the
        #    same key on two resources (two collections) names two distinct operations.
        actor_scope = IdempotencyActorScope.resolve(scope.get("state", {}).get("principal"))
        record_id = _RecordId(actor_scope, scope["method"], scope["path"], key)

        # 2. Attempt the guard INSERT — created means THIS request won and must run the handler.
        claimed_at = datetime.now(UTC)
        begin = await self._store.begin(*record_id, fingerprint, claimed_at)
        if begin.created:
            await self._execute(scope, receive, send, record_id, template, claimed_at)
            return

        # 3. The row already existed. A STALE in-progress guard (its owner stopped renewing it: it
        #    crashed before caching a response) is atomically reclaimed so this retry re-runs instead
        #    of wedging on 409 until the TTL/GC; a live (renewed) one still conflicts below.
        record = begin.record
        if self._is_stale_in_progress(record):
            # 3a. Only the SAME request may take the guard over: another body under this key is a
            #     reuse of the key, rejected like one.
            if record is not None and record.request_fingerprint != fingerprint:
                await IdempotencyReplay.reject(
                    scope,
                    receive,
                    send,
                    422,
                    "Idempotency-Key reused with a different request body.",
                )
                return
            reclaimed = await self._reclaim(scope, receive, send, record_id, template, fingerprint)
            if reclaimed:
                return
            # Lost the reclaim race (a concurrent retry claimed it, or it just completed) → re-read
            # the current incumbent so the normal path can replay a completion or 409 an in-flight one.
            record = await self._store.get(*record_id)

        # 4. Replay the cached response or reject the duplicate (409 in-progress / 422 body reuse).
        await IdempotencyReplay.replay_or_reject(scope, receive, send, record, fingerprint)

    def _is_stale_in_progress(self, record: IdempotencyRecord | None) -> bool:
        """
        Decide whether an existing record is a reclaimable stale in-progress guard.

        Args:
            record (IdempotencyRecord | None): The incumbent record from the lost-race read.

        Returns:
            bool: True only for an ``in_progress`` record whose claim clock predates the in-progress
                TTL horizon — its owner stopped renewing it (a live in-flight request, a completed
                record, a vanished row, or a row with no known clock are all NOT reclaimable).
        """
        # 1. Only an in-progress record with a known claim clock can be judged stale.
        if (
            record is None
            or record.state != IdempotencyState.in_progress
            or record.created_at is None
        ):
            return False
        # 2. Stale iff its last claim or renewal is older than the bounded in-progress window.
        cutoff = datetime.now(UTC) - timedelta(seconds=self._settings.inprogress_ttl_seconds)
        return record.created_at < cutoff

    async def _reclaim(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        record_id: _RecordId,
        template: str,
        fingerprint: str,
    ) -> bool:
        """
        Atomically claim a stale in-progress record and, on success, run the handler once.

        Args:
            scope (Scope): The ASGI connection scope.
            receive (Receive): The replay receive channel (re-feeds the buffered body).
            send (Send): The ASGI send channel.
            record_id (_RecordId): The record's identity.
            template (str): The matched route TEMPLATE (for logs).
            fingerprint (str): sha256 hex of THIS request's body (the same as the stale owner's).

        Returns:
            bool: True when this request won the claim and executed the handler; False when the claim
                was lost (the caller then re-reads + dispatches on the normal replay/reject path).
        """
        # 1. Try the atomic conditional claim (a store error counts as a lost claim).
        claimed_at = datetime.now(UTC)
        won = await self._store.reclaim(*record_id, fingerprint, claimed_at)

        # 2. Won the claim → run the handler exactly once, exactly like a fresh insert would.
        if won:
            await self._execute(scope, receive, send, record_id, template, claimed_at)
            return True
        return False

    async def _execute(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        record_id: _RecordId,
        template: str,
        claimed_at: datetime,
    ) -> None:
        """
        Run the handler once, buffer its response, and cache a definitive outcome (drop a 5xx).

        Args:
            scope (Scope): The ASGI connection scope.
            receive (Receive): The replay receive channel (re-feeds the buffered body).
            send (Send): The ASGI send channel.
            record_id (_RecordId): The identity of the in-progress record this request owns.
            template (str): The matched route TEMPLATE (for logs).
            claimed_at (datetime): The claim clock this request stamped when it won the record.
        """
        # 1. Run the handler with its response buffered (not yet sent to the client), renewing the
        #    record's claim clock meanwhile so a retry never takes this live request for a crashed one.
        heartbeat = IdempotencyHeartbeat(
            self._store,
            actor_scope=record_id.actor_scope,
            method=record_id.method,
            path=record_id.path,
            key=record_id.key,
            claimed_at=claimed_at,
            inprogress_ttl_seconds=self._settings.inprogress_ttl_seconds,
        )
        heartbeat.start()
        buffer = IdempotencyResponseBuffer()
        try:
            await self.app(scope, receive, buffer.send)
        except Exception:
            # 2. The handler raised → NOT replayable: drop the guard row so a retry re-runs, then let
            #    the exception propagate to the outer error handling (nothing was sent to the client).
            await self._store.drop(*record_id, await heartbeat.stop())
            raise
        finally:
            # The heartbeat never outlives the handler, a cancelled request included.
            owned_since = await heartbeat.stop()

        # 3. Cache only a definitive (< 500) outcome whose body fits the cache cap; a 5xx (transient)
        #    or an over-cap response drops the row so a retry re-runs rather than caching an error or
        #    bloating the store with unbounded bytes. Either way the buffered response is flushed below.
        #    Both writes only act while this request still owns the record (its claim clock).
        status = buffer.status
        cacheable = (
            status is not None
            and status < _SERVER_ERROR_FLOOR
            and not buffer.exceeds(self._settings.max_body_bytes)
        )
        if cacheable:
            await self._store.complete(*record_id, owned_since, buffer)
        else:
            if status is not None and status < _SERVER_ERROR_FLOOR:
                logger.warning(
                    f"Idempotency response over the cache cap "
                    f"({self._settings.max_body_bytes}B) on {scope['method']} {template}; "
                    f"not cached (a retry re-executes)."
                )
            await self._store.drop(*record_id, owned_since)

        # 4. Flush the handler's exact response to the client (deferred until the decision was made).
        await buffer.flush(send)

    @staticmethod
    def _header(scope: Scope, name: bytes) -> str | None:
        """
        Read one header value from the raw ASGI header list (case-insensitive byte match).

        Args:
            scope (Scope): The ASGI connection scope.
            name (bytes): The lower-case header name to look up.

        Returns:
            str | None: The decoded, stripped header value, or None when absent or blank.
        """
        # 1. ASGI headers are a list of lower-cased (name, value) byte tuples.
        for header_name, header_value in scope.get("headers", []):
            if header_name == name:
                value = header_value.decode("latin-1").strip()
                return value or None
        return None


__all__ = ["IdempotencyMiddleware"]
