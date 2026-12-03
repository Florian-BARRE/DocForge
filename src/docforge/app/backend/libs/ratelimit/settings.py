# ====== Code Summary ======
# RateLimitSettings — the request-budget configuration the API gates share, built once by the
# composition root from the runtime configuration and injected into every unit that needs it (the
# rate-limit middleware, the auth gate's failure throttle, the audit trail's client-ip resolution).

# ====== Standard Library Imports ======
from dataclasses import dataclass


@dataclass(slots=True)
class RateLimitSettings:
    """
    The per-caller request-budget settings, read by the gates on every request.

    Mutable on purpose: the composition root builds ONE instance and hands it to every gate, so the
    gates always agree, and an in-process override (the test suite flips these per test) reaches all
    of them on the next request.

    Attributes:
        enabled (bool): Whether the budget is enforced (off → the gates are transparent).
        per_minute (int): The rolling per-minute request budget of one caller.
        trust_forwarded_for (bool): Whether the client ip is read from ``X-Forwarded-For`` (only
            behind a trusted proxy) instead of the socket peer.
    """

    enabled: bool
    per_minute: int
    trust_forwarded_for: bool


__all__ = ["RateLimitSettings"]
