# ====== Code Summary ======
# QuotaPolicy — how one node's provider calls treat the account's quota, set per node in the
# collection's blob (so per collection). ``mode=off`` (the default, and what a node without a policy
# gets) keeps today's behaviour byte for byte: the openai SDK retries as configured and nothing is
# read from the responses. ``mode=headers`` makes the calls quota-aware: the SDK's own retries are
# off, every response's rate-limit headers feed the shared budget, a refusal waits in place up to
# ``max_inline_wait_seconds`` and suspends the run beyond it, and ``allowed_hours`` restricts the calls
# to a daily window. QuotaPolicyField is the mixin a node config adds to carry one: absent from the
# stored blob while unset, so existing blobs, presets and their hashes are unchanged. It also refuses
# a config whose smallest possible request (its completion cap, plus an image for a vision node)
# already exceeds the declared per-minute token limit: every call would be refused as too large, so
# the blob is rejected when it is written, not at the first document.

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, ConfigDict, Field, model_validator

# ====== Local Project Imports ======
from .allowed_hours import AllowedHours
from .enums import QuotaMode
from .refusal import DEFAULT_MAX_INLINE_WAIT_SECONDS

# The longest in-place wait a policy may ask for: a worker slot held longer is better given back.
MAX_INLINE_WAIT_SECONDS = 600.0


class QuotaPolicy(BaseModel):
    """
    The quota behaviour of one node's provider calls.

    Attributes:
        mode (QuotaMode): ``off`` (default) or ``headers``.
        allowed_hours (AllowedHours | None): The daily window the calls may go out in; None = always.
        max_inline_wait_seconds (float): The longest ONE call waits in place for a quota, in total
            over its refusals and deferrals, before it suspends the run instead. It is per call: the
            in-place waits of a whole run add up across its calls, bounded only by the job timeout.
        max_inline_refusals (int): The most refusals one call takes in place before it suspends.
        minute_token_limit (int | None): The provider's per-minute token limit, when declared; a
            request above it fails at once instead of waiting.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: QuotaMode = Field(
        default=QuotaMode.OFF,
        description="off: today's behaviour; headers: quota-aware calls (rate-limit headers, wait "
        "or suspend on a refusal, fail at once on a billing refusal). In headers mode the node's "
        "max_retries no longer applies to llm, figure_classify and structgen (the SDK retries are "
        "off and only a refusal is resent; a timeout, transport error or 5xx fails the call), while "
        "vlm keeps its own retry loop.",
    )
    allowed_hours: AllowedHours | None = Field(
        default=None,
        description="Daily window the calls may go out in (e.g. 22:00-04:00 Europe/Paris); "
        "outside it the run waits for the next opening. Requires mode=headers.",
    )
    max_inline_wait_seconds: float = Field(
        default=DEFAULT_MAX_INLINE_WAIT_SECONDS,
        ge=0.0,
        le=MAX_INLINE_WAIT_SECONDS,
        description="Longest total wait spent in place for one call before the run is suspended.",
    )
    max_inline_refusals: int = Field(
        default=5,
        ge=0,
        le=20,
        description="Most quota refusals one call takes in place before the run is suspended.",
    )
    minute_token_limit: int | None = Field(
        default=None,
        gt=0,
        description="The provider's per-minute token limit, when known: a larger request fails at "
        "once (it would be refused at every reset).",
    )

    @model_validator(mode="after")
    def _hours_need_headers(self) -> "QuotaPolicy":
        """Allowed hours are enforced by the quota-aware call only: refuse them when it is off."""
        if self.allowed_hours is not None and self.mode is not QuotaMode.HEADERS:
            raise ValueError("quota.allowed_hours requires quota.mode='headers'.")
        return self

    @property
    def active(self) -> bool:
        """Whether the calls are quota-aware."""
        return self.mode is QuotaMode.HEADERS


class QuotaPolicyField(BaseModel):
    """Mixin of a node config whose provider calls can be quota-aware (its ``quota`` field)."""

    quota: QuotaPolicy | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Quota behaviour of this node's provider calls; unset = mode off.",
    )

    def quota_request_floor(self) -> int:
        """
        The fewest tokens one call of this node counts, whatever its input (default: unknown, 0).

        A node whose config fixes a completion cap overrides it; the provider reserves that cap in
        full, so no request of the node can count less.

        Returns:
            int: The tokens every call counts at least.
        """
        return 0

    @model_validator(mode="after")
    def _floor_fits_the_minute_limit(self) -> "QuotaPolicyField":
        """Refuse a node whose every call is larger than the declared per-minute token limit."""
        limit = self.quota.minute_token_limit if self.quota is not None else None
        floor = self.quota_request_floor()
        if limit is not None and floor > limit:
            raise ValueError(
                f"every call of this node counts at least {floor} tokens (its completion cap), "
                f"above quota.minute_token_limit={limit}: lower max_tokens or raise the limit."
            )
        return self


__all__ = ["MAX_INLINE_WAIT_SECONDS", "QuotaPolicy", "QuotaPolicyField"]
