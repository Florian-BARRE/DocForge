# ====== Code Summary ======
# The decision rules of the shared quota ledger, pure and clock-free (every instant is passed, on the
# Redis server's clock). Two pieces:
#   • DimensionState — what the provider last said about one budget (requests or tokens) of one
#     account-and-model quota: limit, remaining, reset instant, window. ``merged`` folds a new
#     observation into the stored one: inside the same window the lowest ``remaining`` wins (answers
#     can arrive out of order, an older one must not give back budget); a different window replaces it.
#   • QuotaBudget — the admission of one call against those states and the calls still in flight
#     (their reservations): too large when the estimate exceeds the per-minute token limit, deferred
#     to the reset when what is left minus what is held cannot cover the call, granted otherwise. A
#     state whose reset has passed is unknown and never blocks: the provider's headers stay the truth,
#     the ledger only stops callers from overrunning a budget the provider already reported.

# ====== Standard Library Imports ======
from dataclasses import dataclass
from datetime import UTC, datetime

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    QuotaAdmission,
    QuotaDimension,
    QuotaKey,
    QuotaWindow,
    RateLimitWindow,
)

# Two resets this close (seconds) describe the same window: providers round their reset delays.
SAME_WINDOW_TOLERANCE_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class DimensionState:
    """
    One budget of a quota as the provider last reported it.

    Attributes:
        dimension (QuotaDimension): Requests or tokens.
        limit (int): The limit of the reported window.
        remaining (int): What was left in it.
        reset_at (float): When it resets (epoch seconds, Redis server clock).
        window (QuotaWindow): Minute or day.
    """

    dimension: QuotaDimension
    limit: int
    remaining: int
    reset_at: float
    window: QuotaWindow

    @classmethod
    def observed(cls, window: RateLimitWindow, now: float) -> "DimensionState":
        """The state a response's headers describe, its reset placed on the server clock."""
        return cls(
            dimension=window.dimension,
            limit=window.limit,
            remaining=window.remaining,
            reset_at=now + window.reset_seconds,
            window=window.window,
        )

    def is_current(self, now: float) -> bool:
        """Whether the reported window has not reset yet."""
        return self.reset_at > now

    def merged(self, previous: "DimensionState | None", now: float) -> "DimensionState":
        """
        This new observation folded into the stored one.

        Args:
            previous (DimensionState | None): The stored state, None when there is none.
            now (float): The server clock.

        Returns:
            DimensionState: The state to store.
        """
        if previous is None or not previous.is_current(now) or previous.window is not self.window:
            return self
        if abs(self.reset_at - previous.reset_at) > SAME_WINDOW_TOLERANCE_SECONDS:
            return self
        return DimensionState(
            dimension=self.dimension,
            limit=self.limit,
            remaining=min(self.remaining, previous.remaining),
            reset_at=max(self.reset_at, previous.reset_at),
            window=self.window,
        )


@dataclass(frozen=True, slots=True)
class QuotaBudget:
    """
    The admission of one call against a quota's known states and its calls in flight.

    Attributes:
        states (tuple[DimensionState, ...]): The stored states (stale ones are ignored).
        held_requests (int): Calls granted and not yet settled.
        held_tokens (int): The token estimates of those calls.
        now (float): The server clock.
        contention_retry_seconds (float): How soon to try again when only calls in flight (which
            settle within seconds, freeing their reservation) stand in the way.
    """

    states: tuple[DimensionState, ...]
    held_requests: int
    held_tokens: int
    now: float
    contention_retry_seconds: float

    def decide(self, key: QuotaKey, estimate_tokens: int, reservation_id: str) -> QuotaAdmission:
        """
        Admit, defer or refuse one call.

        Args:
            key (QuotaKey): The quota the call counts against.
            estimate_tokens (int): The call's token estimate.
            reservation_id (str): The handle a granted call is held under.

        Returns:
            QuotaAdmission: Too large, deferred to the latest blocking reset, or granted.
        """
        current = [state for state in self.states if state.is_current(self.now)]
        # 1. A call above the per-minute token limit will be refused at every reset.
        for state in current:
            if self.__too_large(state, estimate_tokens):
                return QuotaAdmission.too_large(key, estimate_tokens, state.limit)
        # 2. Every reported budget must cover the call on top of what is in flight.
        blocking = [
            (self.__resume_at(state, estimate_tokens), state)
            for state in current
            if not self.__covers(state, estimate_tokens)
        ]
        if not blocking:
            return QuotaAdmission.granted(key, estimate_tokens, reservation_id)
        resume_at, state = max(blocking, key=lambda pair: pair[0])
        return QuotaAdmission.deferred(
            key,
            estimate_tokens,
            datetime.fromtimestamp(resume_at, UTC),
            dimension=state.dimension,
            window=state.window,
        )

    @staticmethod
    def __too_large(state: DimensionState, estimate_tokens: int) -> bool:
        """Whether the estimate alone exceeds a per-minute token limit (a zero limit is no access)."""
        return (
            state.dimension is QuotaDimension.TOKENS
            and state.window is QuotaWindow.MINUTE
            and 0 < state.limit < estimate_tokens
        )

    def __cost(self, state: DimensionState, estimate_tokens: int) -> tuple[int, int]:
        """What the call needs from ``state``, and what calls in flight already hold of it."""
        if state.dimension is QuotaDimension.REQUESTS:
            return 1, self.held_requests
        return estimate_tokens, self.held_tokens

    def __covers(self, state: DimensionState, estimate_tokens: int) -> bool:
        """Whether ``state`` has room for the call; a zero limit is left to the provider to refuse."""
        if state.limit == 0:
            return True
        need, held = self.__cost(state, estimate_tokens)
        return state.remaining - held >= need

    def __resume_at(self, state: DimensionState, estimate_tokens: int) -> float:
        """The reset, or a short retry when only calls in flight use the room left."""
        need, _ = self.__cost(state, estimate_tokens)
        if state.remaining >= need:
            return min(state.reset_at, self.now + self.contention_retry_seconds)
        return state.reset_at


__all__ = ["SAME_WINDOW_TOLERANCE_SECONDS", "DimensionState", "QuotaBudget"]
