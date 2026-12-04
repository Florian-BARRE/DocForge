# ====== Code Summary ======
# RedisQuotaLedger — the shared quota budget every worker process sees, installed as the process-wide
# QuotaGate at worker startup. Per account-and-model quota (``QuotaKey``: a fingerprint, never the API
# key) it keeps what the provider last reported (``x-ratelimit-*`` headers) and the calls granted but
# not yet answered, so that N workers do not all send into a budget the provider already said was
# spent: a call is deferred to the reset when what is left minus what is in flight cannot cover it,
# and refused as too large when it exceeds the per-minute token limit. No share is reserved for other
# applications of the same account: the headers count the whole account, and the next one recalibrates.
#
# Failure policy: the ledger FAILS OPEN. Redis unreachable, a command refused (an ACL without
# ``~docforge:*``) or a race lost too often → the call is granted without a reservation, with one
# warning when the ledger degrades and one line when it recovers (never a warning per call). A real
# provider refusal still parks the run, so failing open stays correct, only less economical.
# ``check_writable`` runs at startup and warns when the ACL refuses the ledger's keys.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass
from redis.asyncio import Redis
from redis.exceptions import RedisError

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    QuotaAdmission,
    QuotaGate,
    QuotaKey,
    QuotaUsage,
    RateLimitHeaders,
)

# ====== Local Project Imports ======
from .ledger_store import KEY_PREFIX, LedgerContention, RedisQuotaStore

# Socket timeout of the ledger's Redis client: past it a call goes out without the shared budget.
REDIS_TIMEOUT_SECONDS = 5.0
# Optimistic attempts per Redis operation before the ledger fails open for that call.
_MAX_ATTEMPTS = 5
# How soon a call blocked only by calls in flight is told to try again (they settle within seconds).
_CONTENTION_RETRY_SECONDS = 5.0
# The errors that make the ledger fail open (unreachable, refused by an ACL, contended).
_DEGRADED = (RedisError, OSError, LedgerContention)


class RedisQuotaLedger(QuotaGate, LoggerClass):
    """A shared, fail-open quota budget per account and model, kept in Redis."""

    def __init__(self, redis: Redis, reservation_seconds: float) -> None:
        """
        Args:
            redis (Redis): The shared async Redis client (the arq broker's server).
            reservation_seconds (float): How long a granted call counts against the budget when it is
                never settled (a crashed worker); a settled call frees it at once. Must be > 0.

        Raises:
            ValueError: A non-positive ``reservation_seconds``.
        """
        LoggerClass.__init__(self)
        if reservation_seconds <= 0:
            raise ValueError("reservation_seconds must be > 0.")
        self._store = RedisQuotaStore(redis, _MAX_ATTEMPTS, _CONTENTION_RETRY_SECONDS)
        self._reservation_seconds = reservation_seconds
        self._degraded = False

    # ───── Health ─────

    async def check_writable(self) -> bool:
        """
        Whether the ledger can write its keys (startup check); a refusal is logged as a warning.

        Returns:
            bool: True when a probe key under ``docforge:quota:`` was written and deleted.
        """
        try:
            await self._store.probe()
        except (RedisError, OSError) as error:
            self.logger.warning(
                f"Quota ledger cannot write its Redis keys ({type(error).__name__}): the shared "
                f"quota budget fails open (only a real provider refusal parks a run). Grant the "
                f"worker's Redis user the key pattern '{KEY_PREFIX}*' (e.g. '~docforge:*')."
            )
            return False
        self.logger.info(f"Quota ledger ready (keys '{KEY_PREFIX}*')")
        return True

    def __fail_open(self, operation: str, error: BaseException) -> None:
        """Log the first failure of a degraded run; the following ones stay quiet."""
        if not self._degraded:
            self._degraded = True
            self.logger.warning(
                f"Quota ledger unavailable on {operation} ({type(error).__name__}): calls go out "
                f"without the shared budget until Redis answers again"
            )

    def __recovered(self) -> None:
        """Log once that the ledger answers again."""
        if self._degraded:
            self._degraded = False
            self.logger.info("Quota ledger available again: the shared budget applies")

    # ───── QuotaGate ─────

    async def admit(self, key: QuotaKey, estimate_tokens: int) -> QuotaAdmission:
        """Grant, defer or refuse against the shared budget; grant without reservation on failure."""
        reservation_id = uuid.uuid4().hex
        try:
            admission = await self._store.admit(
                key, estimate_tokens, reservation_id, self._reservation_seconds
            )
        except _DEGRADED as error:
            self.__fail_open("admit", error)
            return QuotaAdmission.granted(key, estimate_tokens)
        self.__recovered()
        if not admission.admitted:
            self.logger.info(
                f"Quota {admission.outcome} (account={key.account_fp}, model={key.model}, "
                f"estimate={estimate_tokens}, dimension={admission.dimension}, "
                f"window={admission.window}, resume_at={admission.resume_at})"
            )
        return admission

    async def observe(
        self,
        admission: QuotaAdmission,
        headers: RateLimitHeaders,
        usage: QuotaUsage | None,
    ) -> None:
        """
        Record the provider's reported windows and settle the call.

        ``usage`` is not needed: the provider's ``remaining`` already counts the call.
        """
        _ = usage
        try:
            await self._store.observe(admission.key, admission.reservation_id, headers.windows)
        except _DEGRADED as error:
            self.__fail_open("observe", error)
            return
        self.__recovered()

    async def release(self, admission: QuotaAdmission) -> None:
        """Free the reservation of a call that got no answer."""
        try:
            await self._store.release(admission.key, admission.reservation_id)
        except _DEGRADED as error:
            self.__fail_open("release", error)
            return
        self.__recovered()


__all__ = ["REDIS_TIMEOUT_SECONDS", "RedisQuotaLedger"]
