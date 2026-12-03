# ====== Code Summary ======
# AuditSettings — the audit-trail configuration, built once by the composition root from the runtime
# configuration and injected into the audit middleware.

# ====== Standard Library Imports ======
from dataclasses import dataclass


@dataclass(slots=True)
class AuditSettings:
    """
    The audit-trail settings, read by the audit middleware on every request.

    Mutable on purpose, like the other gate settings: the composition root builds ONE instance, and an
    in-process override (the test suite flips it per test) applies on the next request.

    Attributes:
        enabled (bool): Whether mutating API requests are recorded (off → transparent passthrough).
    """

    enabled: bool


__all__ = ["AuditSettings"]
