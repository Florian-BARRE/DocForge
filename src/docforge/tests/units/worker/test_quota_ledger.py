# ====== Code Summary ======
# RedisQuotaLedger on fakeredis (two ledgers on one server = two worker processes): what one worker
# observes defers the other's calls until the reset, calls in flight hold the room left, a settled or
# released call frees it, an unsettled one expires, a stale answer never gives budget back, a call
# above the per-minute token limit is too large. No key, log line or admission carries the API key.
# Failure: Redis down, a refused command (ACL) or lost races grant the call without a reservation
# (fail open), with one warning per degradation, never one per call, and a recovery line; the startup
# write check warns when the ACL refuses the ledger's keys.

# ====== Standard Library Imports ======
import asyncio
from datetime import UTC, datetime, timedelta

# ====== Third-Party Library Imports ======
import fakeredis
import pytest
from quota_ledger import KEY_PREFIX, RedisQuotaLedger, redis_quota_ledger
from quota_ledger.ledger_store import LedgerContention, RedisQuotaStore
from redis.asyncio.client import Pipeline
from redis.exceptions import NoPermissionError, WatchError

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    AdmissionOutcome,
    QuotaAdmission,
    QuotaKey,
    QuotaUsage,
    QuotaWaitReason,
    RateLimitHeaders,
)

API_KEY = "sk-live-FAKE-0123456789abcdef"  # gitleaks:allow — a fake key that must never be stored
KEY = QuotaKey.for_account("https://provider.example.test/v1", API_KEY, "model-a")


def _headers(
    remaining_requests: int, reset: str = "40s", *, tokens: int | None = None
) -> RateLimitHeaders:
    raw = {
        "x-ratelimit-limit-requests": "50",
        "x-ratelimit-remaining-requests": str(remaining_requests),
        "x-ratelimit-reset-requests": reset,
    }
    if tokens is not None:
        raw |= {
            "x-ratelimit-limit-tokens": "128000",
            "x-ratelimit-remaining-tokens": str(tokens),
            "x-ratelimit-reset-tokens": reset,
        }
    return RateLimitHeaders.parse(raw)


def _two_workers(server: fakeredis.FakeServer, reservation_seconds: float = 60.0):
    return [
        RedisQuotaLedger(fakeredis.FakeAsyncRedis(server=server), reservation_seconds)
        for _ in range(2)
    ]


class _Warnings:
    """Stands in for a ledger's logger and captures its lines by level."""

    def __init__(self, ledger: RedisQuotaLedger, monkeypatch: pytest.MonkeyPatch) -> None:
        self.warnings: list[str] = []
        self.infos: list[str] = []
        monkeypatch.setattr(ledger, "logger", self)

    def warning(self, message: str) -> None:
        self.warnings.append(message)

    def info(self, message: str) -> None:
        self.infos.append(message)


# ───── The shared budget ─────


async def test_what_one_worker_observes_defers_the_other_until_the_reset() -> None:
    first, second = _two_workers(fakeredis.FakeServer())
    admission = await first.admit(KEY, 100)
    assert admission.admitted and admission.reservation_id
    await first.observe(admission, _headers(0, "30s"), QuotaUsage(80, 20))

    deferred = await second.admit(KEY, 100)
    assert deferred.outcome is AdmissionOutcome.DEFERRED
    assert deferred.reason is QuotaWaitReason.PROVIDER_QUOTA
    expected = datetime.now(UTC) + timedelta(seconds=30)
    assert deferred.resume_at is not None
    assert abs((deferred.resume_at - expected).total_seconds()) < 2


async def test_calls_in_flight_hold_the_room_left_until_settled() -> None:
    first, second = _two_workers(fakeredis.FakeServer())
    seed = await first.admit(KEY, 10)
    await first.observe(seed, _headers(2), None)
    held = [await first.admit(KEY, 10), await second.admit(KEY, 10)]
    assert all(admission.admitted for admission in held)

    blocked = await second.admit(KEY, 10)
    assert blocked.outcome is AdmissionOutcome.DEFERRED
    assert blocked.resume_at is not None
    assert blocked.resume_at - datetime.now(UTC) <= timedelta(seconds=6)  # a short retry

    await first.release(held[0])  # no answer: its room is free again
    assert (await second.admit(KEY, 10)).admitted


async def test_an_unsettled_reservation_expires() -> None:
    ledger = RedisQuotaLedger(fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer()), 0.05)
    seed = await ledger.admit(KEY, 10)
    await ledger.observe(seed, _headers(1), None)
    assert (await ledger.admit(KEY, 10)).admitted  # never settled (a crashed worker)
    assert not (await ledger.admit(KEY, 10)).admitted
    await asyncio.sleep(0.1)
    assert (await ledger.admit(KEY, 10)).admitted


async def test_a_reservation_outlives_the_hold_of_its_call() -> None:
    """A call that may stay out longer than the default lease is counted until its hold ends."""
    server = fakeredis.FakeServer()
    ledger = RedisQuotaLedger(fakeredis.FakeAsyncRedis(server=server), 0.05)
    seed = await ledger.admit(KEY, 10)
    await ledger.observe(seed, _headers(1), None)
    assert (await ledger.admit(KEY, 10, hold_seconds=600)).admitted  # a slow call, still out
    await asyncio.sleep(0.1)  # past the default lease
    assert not (await ledger.admit(KEY, 10)).admitted
    redis = fakeredis.FakeAsyncRedis(server=server)
    inflight = f"{RedisQuotaStore.key_base(KEY)}:inflight"
    assert await redis.ttl(inflight) > 600


@pytest.mark.parametrize(
    ("hold", "lease"),
    [(None, 300.0), (60.0, 300.0), (400.0, 430.0), (float("nan"), 300.0), (-1.0, 300.0)],
)
def test_the_lease_is_the_longer_of_the_default_and_the_hold(hold, lease) -> None:
    ledger = RedisQuotaLedger(fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer()), 300.0)
    assert ledger.lease_seconds(hold) == lease


async def test_a_stale_answer_never_gives_budget_back() -> None:
    first, second = _two_workers(fakeredis.FakeServer())
    a, b = await first.admit(KEY, 10), await second.admit(KEY, 10)
    await first.observe(a, _headers(0, "40s"), None)
    await second.observe(b, _headers(9, "40s"), None)  # sent earlier, answered later
    assert not (await first.admit(KEY, 10)).admitted


async def test_a_call_above_the_per_minute_token_limit_is_too_large() -> None:
    (ledger,) = _two_workers(fakeredis.FakeServer())[:1]
    seed = await ledger.admit(KEY, 10)
    await ledger.observe(seed, _headers(40, tokens=100_000), None)
    admission = await ledger.admit(KEY, 200_000)
    assert admission.outcome is AdmissionOutcome.TOO_LARGE
    assert admission.limit == 128_000


async def test_quotas_are_kept_apart_per_model() -> None:
    (ledger,) = _two_workers(fakeredis.FakeServer())[:1]
    seed = await ledger.admit(KEY, 10)
    await ledger.observe(seed, _headers(0), None)
    other = QuotaKey.for_account("https://provider.example.test/v1", API_KEY, "model-b")
    assert (await ledger.admit(other, 10)).admitted


async def test_no_key_and_no_log_line_carries_the_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    server = fakeredis.FakeServer()
    redis = fakeredis.FakeAsyncRedis(server=server)
    ledger = RedisQuotaLedger(redis, 60.0)
    logs = _Warnings(ledger, monkeypatch)
    seed = await ledger.admit(KEY, 10)
    await ledger.observe(seed, _headers(0), None)
    deferred = await ledger.admit(KEY, 10)
    keys = [key.decode() for key in await redis.keys("*")]
    assert keys and all(key.startswith(KEY_PREFIX) for key in keys)
    dumped = " ".join(keys + logs.infos + logs.warnings + [repr(deferred)])
    for value in await redis.hgetall(f"{RedisQuotaStore.key_base(KEY)}:state"):
        dumped += value.decode()
    assert API_KEY not in dumped and "sk-" not in dumped
    assert KEY.account_fp in dumped  # the fingerprint is what identifies the account


async def test_every_key_expires_on_its_own() -> None:
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    ledger = RedisQuotaLedger(redis, 60.0)
    seed = await ledger.admit(KEY, 10)
    await ledger.observe(seed, _headers(5), None)
    await ledger.admit(KEY, 10)
    for key in await redis.keys("*"):
        assert 0 < await redis.ttl(key) <= 60 + 60


# ───── Failing open ─────


async def test_redis_down_grants_without_reservation_and_warns_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = fakeredis.FakeServer()
    ledger = RedisQuotaLedger(fakeredis.FakeAsyncRedis(server=server), 60.0)
    logs = _Warnings(ledger, monkeypatch)
    server.connected = False
    first = await ledger.admit(KEY, 10)
    second = await ledger.admit(KEY, 10)
    assert first == QuotaAdmission.granted(KEY, 10) and second.admitted
    await ledger.observe(first, _headers(0), None)
    await ledger.release(first)
    assert len(logs.warnings) == 1 and "ConnectionError" in logs.warnings[0]

    server.connected = True
    assert (await ledger.admit(KEY, 10)).reservation_id
    assert any("available again" in line for line in logs.infos)


class _AclRefusingRedis(fakeredis.FakeAsyncRedis):
    """A Redis whose ACL refuses every key the ledger touches (``~arq:*`` only)."""

    async def execute_command(self, *args, **options):
        raise NoPermissionError("No permissions to access a key")

    def pipeline(self, transaction: bool = True, shard_hint=None):
        raise NoPermissionError("No permissions to access a key")


async def test_an_acl_refusal_fails_open_and_is_warned_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = RedisQuotaLedger(_AclRefusingRedis(server=fakeredis.FakeServer()), 60.0)
    logs = _Warnings(ledger, monkeypatch)
    assert await ledger.check_writable() is False
    assert "~docforge:*" in logs.warnings[0] and "fails open" in logs.warnings[0]
    assert (await ledger.admit(KEY, 10)).admitted


async def test_a_writable_redis_passes_the_startup_check(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    ledger = RedisQuotaLedger(redis, 60.0)
    logs = _Warnings(ledger, monkeypatch)
    assert await ledger.check_writable() is True
    assert logs.warnings == [] and await redis.keys("*") == []


async def test_lost_races_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = RedisQuotaLedger(fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer()), 60.0)
    logs = _Warnings(ledger, monkeypatch)

    async def contended(*args, **kwargs):
        raise LedgerContention("quota fp:model: admission kept losing races")

    monkeypatch.setattr(RedisQuotaStore, "admit", contended)
    admission = await ledger.admit(KEY, 10)
    assert admission.admitted and admission.reservation_id is None
    assert "contended" in logs.warnings[0] and "unavailable" not in logs.warnings[0]


@pytest.mark.parametrize("seconds", [0, -1.0, float("nan"), float("inf")])
def test_a_reservation_length_must_be_finite_and_positive(seconds: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        RedisQuotaLedger(fakeredis.FakeAsyncRedis(), seconds)


async def test_an_unreadable_stored_cost_counts_as_zero() -> None:
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    ledger = RedisQuotaLedger(redis, 60.0)
    base = RedisQuotaStore.key_base(KEY)
    await redis.zadd(f"{base}:inflight", {"r-bad": 9e12, "r-neg": 9e12})
    await redis.hset(f"{base}:cost", mapping={"r-bad": "x", "r-neg": "-5"})
    admission = await ledger.admit(KEY, 10)
    assert admission.admitted and admission.reservation_id


async def test_a_slow_redis_fails_open_within_the_operation_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger = RedisQuotaLedger(fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer()), 60.0)
    logs = _Warnings(ledger, monkeypatch)
    monkeypatch.setattr(redis_quota_ledger, "OPERATION_TIMEOUT_SECONDS", 0.05)

    async def hang(*args, **kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(RedisQuotaStore, "admit", hang)
    started = asyncio.get_running_loop().time()
    admission = await ledger.admit(KEY, 10)
    assert admission.admitted and admission.reservation_id is None
    assert asyncio.get_running_loop().time() - started < 1.0
    assert "TimeoutError" in logs.warnings[0]


async def test_a_long_model_id_is_bounded_in_the_key() -> None:
    long_key = QuotaKey.for_account("https://provider.example.test/v1", API_KEY, "m" * 500)
    base = RedisQuotaStore.key_base(long_key)
    assert len(base) < 64 and base.startswith(KEY_PREFIX) and "sha256-" in base
    assert RedisQuotaStore.key_base(KEY).endswith(":model-a")
    ledger = RedisQuotaLedger(fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer()), 60.0)
    assert (await ledger.admit(long_key, 10)).admitted


async def test_every_race_lost_raises_contention_and_still_settles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())
    store = RedisQuotaStore(redis, max_attempts=3, contention_retry_seconds=5.0)
    await redis.zadd(f"{RedisQuotaStore.key_base(KEY)}:inflight", {"r-held": 9e12})
    original = Pipeline.execute
    attempts = 0

    async def lose_watched_races(self, raise_on_error: bool = True):
        nonlocal attempts
        if self.watching:
            attempts += 1
            raise WatchError("a concurrent writer touched the key")
        return await original(self, raise_on_error)

    monkeypatch.setattr(Pipeline, "execute", lose_watched_races)
    with pytest.raises(LedgerContention):
        await store.admit(KEY, 10, "r-new", 60.0)
    assert attempts == 3
    with pytest.raises(LedgerContention):
        await store.observe(KEY, "r-held", _headers(5).windows)
    # The observation was lost, but the reservation was still given back.
    assert await redis.zcard(f"{RedisQuotaStore.key_base(KEY)}:inflight") == 0
