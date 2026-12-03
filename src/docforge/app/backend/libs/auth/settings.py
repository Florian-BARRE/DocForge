# ====== Code Summary ======
# AuthSettings — the authentication configuration, built once by the composition root from the runtime
# configuration and injected into the authenticator and its key cache.

# ====== Standard Library Imports ======
from dataclasses import dataclass


@dataclass(slots=True)
class AuthSettings:
    """
    The authentication settings, read on every request by the authenticator and its key cache.

    Mutable on purpose, like the other gate settings: the composition root builds ONE instance, and an
    in-process override (the test suite flips these per test) applies on the next request.

    Attributes:
        enabled (bool): Whether ``/api/v1`` requires a bearer key (off → a synthetic root principal).
        key_cache_ttl_seconds (float): How long a key lookup is cached in-process (0 disables).
    """

    enabled: bool
    key_cache_ttl_seconds: float


__all__ = ["AuthSettings"]
