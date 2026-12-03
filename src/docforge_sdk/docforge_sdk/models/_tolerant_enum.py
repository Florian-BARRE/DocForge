# ====== Code Summary ======
# TolerantStrEnum — a StrEnum that parses a value it does not know as its ``UNKNOWN`` member instead of
# raising. Used for the enums the server may extend in a later release (the collection list's health
# vocabulary): an older SDK then keeps listing collections when a newer server sends a new value,
# rather than failing the whole response on one field.

# ====== Standard Library Imports ======
from enum import StrEnum
from typing import Any


class TolerantStrEnum(StrEnum):
    """A StrEnum whose subclasses declare ``UNKNOWN = "unknown"``; an unknown value maps to it."""

    @classmethod
    def _missing_(cls, value: object) -> Any:
        """Map any value the enum does not declare to ``UNKNOWN`` (None, i.e. raise, if absent)."""
        return cls.__members__.get("UNKNOWN")


__all__ = ["TolerantStrEnum"]
