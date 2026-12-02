# ====== Code Summary ======
# QuotaUsage — what one successful call consumed, as a provider counts it against its token limits.
# Cached prompt tokens are already inside ``prompt_tokens`` but count for only a fifth of their size:
# counted = prompt + completion − 0.8 × cached, rounded to the nearest integer. Built from the
# ``usage`` block of an OpenAI-compatible response (``prompt_tokens_details.cached_tokens`` is 0 when
# the model does not report it). A refused or failed call is not counted at all: it has no usage.

# ====== Standard Library Imports ======
import math
from dataclasses import dataclass

# The share of a cached prompt token that still counts against a token limit.
_CACHED_TOKEN_WEIGHT = 0.2


@dataclass(frozen=True, slots=True)
class QuotaUsage:
    """
    The tokens one successful call consumed.

    Attributes:
        prompt_tokens (int): Prompt tokens, cached ones included.
        completion_tokens (int): Generated tokens.
        cached_tokens (int): The part of ``prompt_tokens`` served from the provider's cache.
    """

    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int = 0

    def __post_init__(self) -> None:
        """Reject impossible counts at once rather than charge a wrong budget later."""
        if min(self.prompt_tokens, self.completion_tokens, self.cached_tokens) < 0:
            raise ValueError("Token counts must be >= 0.")
        if self.cached_tokens > self.prompt_tokens:
            raise ValueError("cached_tokens cannot exceed prompt_tokens.")

    @property
    def counted_tokens(self) -> int:
        """The tokens charged against the provider's token limits (half-up rounding)."""
        uncached = self.prompt_tokens - self.cached_tokens
        weighted = uncached + self.completion_tokens + _CACHED_TOKEN_WEIGHT * self.cached_tokens
        return math.floor(weighted + 0.5)


__all__ = ["QuotaUsage"]
