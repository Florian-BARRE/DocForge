# ====== Code Summary ======
# RedisQuotaStore — the Redis data model of the shared quota ledger. Three keys per account-and-model
# quota, under ``docforge:quota:<account fingerprint>:<model>`` (the fingerprint, never the API key):
#   • ``…:state``     hash — per dimension (requests, tokens): limit, remaining, reset_at, window, as
#                     the provider last reported them (reset_at on the Redis server clock).
#   • ``…:inflight``  sorted set — member = a granted call's reservation id, score = its EXPIRY.
#   • ``…:cost``      hash — reservation id → the call's token estimate.
# Every instant is the Redis server's ``TIME``, never a worker's clock. Admission and observation are
# optimistic WATCH/MULTI transactions, like the embed limiter's lease store: ordinary commands an
# ACL on ``~docforge:*`` allows, no script to load. A lost race retries a bounded number of times,
# then raises ``LedgerContention`` (the ledger then fails open). A reservation nobody settles (a
# crashed worker) simply expires; every key expires on its own once nothing refers to it. A model id
# longer than MAX_MODEL_SEGMENT is replaced in the key by a short digest, so every key stays bounded.
# A stored value that is not readable (a cost that is not a count) never raises: it counts as 0.

# ====== Standard Library Imports ======
import hashlib
import math
from collections.abc import Iterable

# ====== Third-Party Library Imports ======
from redis.asyncio import Redis
from redis.asyncio.client import Pipeline
from redis.exceptions import WatchError

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    MAX_RESET_SECONDS,
    QuotaAdmission,
    QuotaDimension,
    QuotaKey,
    QuotaWindow,
    RateLimitWindow,
)

# ====== Local Project Imports ======
from .budget import DimensionState, QuotaBudget

KEY_PREFIX = "docforge:quota:"
# The key the startup write check touches (and deletes at once).
PROBE_KEY = f"{KEY_PREFIX}probe"
# Extra seconds a key outlives what it describes (crash-safe garbage collection).
_KEY_TTL_MARGIN_SECONDS = 60
_FIELDS = ("limit", "remaining", "reset_at", "window")
# The longest model id kept as is in a key; a longer one becomes a digest.
MAX_MODEL_SEGMENT = 64
_MODEL_DIGEST_LENGTH = 16


class LedgerContention(Exception):
    """Every optimistic attempt lost its race: too many concurrent writers on one quota."""


class RedisQuotaStore:
    """The state, in-flight and cost keys of every quota, on one Redis server."""

    def __init__(self, redis: Redis, max_attempts: int, contention_retry_seconds: float) -> None:
        """
        Args:
            redis (Redis): The shared async Redis client.
            max_attempts (int): Optimistic attempts per operation before ``LedgerContention``.
            contention_retry_seconds (float): How soon a call blocked only by calls in flight is
                told to try again.
        """
        self._redis = redis
        self._max_attempts = max_attempts
        self._contention_retry = contention_retry_seconds

    # ───── Keys ─────

    @staticmethod
    def key_base(key: QuotaKey) -> str:
        """The common prefix of one quota's keys (fingerprint and model, never the API key)."""
        model = key.model
        if len(model) > MAX_MODEL_SEGMENT:
            digest = hashlib.sha256(model.encode()).hexdigest()[:_MODEL_DIGEST_LENGTH]
            model = f"sha256-{digest}"
        return f"{KEY_PREFIX}{key.account_fp}:{model}"

    @classmethod
    def __keys(cls, key: QuotaKey) -> tuple[str, str, str]:
        """The state, in-flight and cost keys of ``key``."""
        base = cls.key_base(key)
        return f"{base}:state", f"{base}:inflight", f"{base}:cost"

    # ───── Helpers ─────

    @staticmethod
    def __text(value: bytes | str) -> str:
        """A Redis reply as text (the client may return bytes)."""
        return value.decode() if isinstance(value, bytes) else value

    @classmethod
    def __count(cls, value: bytes | str | None) -> int:
        """A stored token count; a missing or unreadable one counts as 0 (never an error)."""
        if value is None:
            return 0
        text = cls.__text(value).strip()
        return int(text) if text.isdigit() and text.isascii() else 0

    @staticmethod
    def __server_now(time_reply: tuple[int, int]) -> float:
        """A Redis ``TIME`` reply (seconds, microseconds) as epoch seconds."""
        seconds, micros = time_reply
        return int(seconds) + int(micros) / 1_000_000

    @classmethod
    def __decode_states(
        cls, raw: dict[bytes | str, bytes | str]
    ) -> dict[QuotaDimension, DimensionState]:
        """The stored states; a dimension with a missing or unreadable field is skipped."""
        fields = {cls.__text(name): cls.__text(value) for name, value in raw.items()}
        states: dict[QuotaDimension, DimensionState] = {}
        for dimension in QuotaDimension:
            values = [fields.get(f"{dimension}:{name}") for name in _FIELDS]
            try:
                limit, remaining, reset_at, window = values
                states[dimension] = DimensionState(
                    dimension=dimension,
                    limit=int(limit or ""),
                    remaining=int(remaining or ""),
                    reset_at=float(reset_at or ""),
                    window=QuotaWindow(window),
                )
            except (TypeError, ValueError):
                continue
        return states

    @staticmethod
    def __encode_state(state: DimensionState) -> dict[str, str]:
        """The hash fields of one state."""
        prefix = state.dimension.value
        return {
            f"{prefix}:limit": str(state.limit),
            f"{prefix}:remaining": str(state.remaining),
            f"{prefix}:reset_at": repr(state.reset_at),
            f"{prefix}:window": state.window.value,
        }

    async def __live_reservations(
        self, pipe: Pipeline, inflight: str, cost: str, now: float
    ) -> tuple[list[str], list[str], int, float]:
        """The live and expired reservation ids, the tokens the live ones hold, their last expiry."""
        scored = await pipe.zrangebyscore(inflight, f"({now}", "+inf", withscores=True)
        live = [self.__text(member) for member, _ in scored]
        last_expiry = max((float(score) for _, score in scored), default=now)
        expired = [self.__text(m) for m in await pipe.zrangebyscore(inflight, "-inf", now)]
        held = 0
        if live:
            for value in await pipe.hmget(cost, live):
                held += self.__count(value)
        return live, expired, held, last_expiry

    def __purge(
        self, pipe: Pipeline, inflight: str, cost: str, now: float, ids: Iterable[str]
    ) -> None:
        """Queue the removal of expired reservations (inside a MULTI)."""
        pipe.zremrangebyscore(inflight, "-inf", now)
        expired = list(ids)
        if expired:
            pipe.hdel(cost, *expired)

    # ───── Operations ─────

    async def admit(
        self, key: QuotaKey, estimate_tokens: int, reservation_id: str, lease_seconds: float
    ) -> QuotaAdmission:
        """
        Decide one call and, when granted, hold its reservation until settled or expired.

        Raises:
            LedgerContention: Every attempt lost its race.
            RedisError | OSError: Redis is unreachable or refuses the command (ACL).
        """
        state_key, inflight, cost = self.__keys(key)
        for _ in range(self._max_attempts):
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    # 1. Snapshot under WATCH: the reported states and the calls in flight.
                    await pipe.watch(state_key, inflight)
                    now = self.__server_now(await pipe.time())
                    states = self.__decode_states(await pipe.hgetall(state_key))
                    live, expired, held, last_expiry = await self.__live_reservations(
                        pipe, inflight, cost, now
                    )
                    admission = QuotaBudget(
                        states=tuple(states.values()),
                        held_requests=len(live),
                        held_tokens=held,
                        now=now,
                        contention_retry_seconds=self._contention_retry,
                    ).decide(key, estimate_tokens, reservation_id)
                    if not admission.admitted:
                        await pipe.unwatch()
                        return admission
                    # 2. Commit: purge expired reservations, hold this one.
                    expiry = now + lease_seconds
                    # Leases differ (a call's hold can exceed the default): the keys outlive the
                    # longest one in flight, never only the newest.
                    ttl = math.ceil(max(expiry, last_expiry) - now) + _KEY_TTL_MARGIN_SECONDS
                    pipe.multi()
                    self.__purge(pipe, inflight, cost, now, expired)
                    pipe.zadd(inflight, {reservation_id: expiry})
                    pipe.hset(cost, reservation_id, str(estimate_tokens))
                    pipe.expire(inflight, ttl)
                    pipe.expire(cost, ttl)
                    await pipe.execute()
                    return admission
                except WatchError:
                    continue
        raise LedgerContention(f"quota {key.account_fp}:{key.model}: admission kept losing races")

    async def observe(
        self, key: QuotaKey, reservation_id: str | None, windows: tuple[RateLimitWindow, ...]
    ) -> None:
        """
        Settle a reservation and fold the provider's reported windows into the stored states.

        Raises:
            LedgerContention: Every attempt lost its race (the reservation is still released).
            RedisError | OSError: Redis is unreachable or refuses the command (ACL).
        """
        if not windows:
            await self.release(key, reservation_id)
            return
        state_key, _, _ = self.__keys(key)
        for _ in range(self._max_attempts):
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    # 1. Snapshot the stored states under WATCH.
                    await pipe.watch(state_key)
                    now = self.__server_now(await pipe.time())
                    stored = self.__decode_states(await pipe.hgetall(state_key))
                    merged = [
                        DimensionState.observed(window, now).merged(
                            stored.get(window.dimension), now
                        )
                        for window in windows
                    ]
                    longest = max(state.reset_at for state in (*stored.values(), *merged))
                    ttl = int(min(max(longest - now, 0.0), MAX_RESET_SECONDS))
                    # 2. Commit the merged states and settle the reservation in one MULTI.
                    pipe.multi()
                    for state in merged:
                        pipe.hset(state_key, mapping=self.__encode_state(state))
                    pipe.expire(state_key, ttl + _KEY_TTL_MARGIN_SECONDS)
                    self.__queue_release(pipe, key, reservation_id)
                    await pipe.execute()
                    return
                except WatchError:
                    continue
        await self.release(key, reservation_id)
        raise LedgerContention(f"quota {key.account_fp}:{key.model}: observation kept losing races")

    async def release(self, key: QuotaKey, reservation_id: str | None) -> None:
        """Drop a reservation (the call is settled or got no answer); nothing when there is none."""
        if reservation_id is None:
            return
        pipe = self._redis.pipeline(transaction=True)
        self.__queue_release(pipe, key, reservation_id)
        await pipe.execute()

    def __queue_release(self, pipe: Pipeline, key: QuotaKey, reservation_id: str | None) -> None:
        """Queue the removal of one reservation."""
        if reservation_id is None:
            return
        _, inflight, cost = self.__keys(key)
        pipe.zrem(inflight, reservation_id)
        pipe.hdel(cost, reservation_id)

    async def probe(self) -> None:
        """
        Write then delete a short-lived key under the ledger's prefix.

        Raises:
            RedisError | OSError: The write is refused (an ACL without ``~docforge:*``) or Redis is
                unreachable.
        """
        await self._redis.set(PROBE_KEY, "1", px=10_000)
        await self._redis.delete(PROBE_KEY)


__all__ = ["KEY_PREFIX", "MAX_MODEL_SEGMENT", "PROBE_KEY", "LedgerContention", "RedisQuotaStore"]
