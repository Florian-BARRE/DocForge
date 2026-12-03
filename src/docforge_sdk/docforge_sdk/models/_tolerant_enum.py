# ====== Code Summary ======
# TolerantStrEnum — a StrEnum that parses a value it does not know as its ``UNKNOWN`` member instead of
# raising. Used for the enums the server may extend in a later release (the collection list's health
# vocabulary): an older SDK then keeps listing collections when a newer server sends a new value,
# rather than failing the whole response on one field. The tolerance is for RESPONSES only: a request
# field typed with such an enum validates through DeclaredMember, which refuses any value the enum
# does not declare (``unknown`` included), so a caller's typo fails at the client, naming the field.

# ====== Standard Library Imports ======
from enum import StrEnum
from typing import Any


class TolerantStrEnum(StrEnum):
    """A StrEnum whose subclasses declare ``UNKNOWN = "unknown"``; an unknown value maps to it."""

    @classmethod
    def _missing_(cls, value: object) -> Any:
        """Map any value the enum does not declare to ``UNKNOWN`` (None, i.e. raise, if absent)."""
        return cls.__members__.get("UNKNOWN")


class DeclaredMember:
    """
    A before-validator for a REQUEST field typed with a TolerantStrEnum: only declared values pass.

    Called from the request model's ``mode="before"`` field validator; the response models keep the
    bare enum, so an unknown value the server sends still parses as ``UNKNOWN``.
    """

    def __init__(self, enum_class: type[TolerantStrEnum]) -> None:
        """
        Args:
            enum_class (type[TolerantStrEnum]): The enum whose declared values are accepted.
        """
        self._enum_class = enum_class
        self._allowed = [member.value for member in enum_class if member.name != "UNKNOWN"]

    def __call__(self, value: object) -> TolerantStrEnum:
        """
        Return the member for a declared value; raise for anything else.

        Args:
            value (object): The value given for the request field.

        Returns:
            TolerantStrEnum: The member named by ``value``.

        Raises:
            ValueError: When ``value`` is not a declared value (``unknown`` is never one).
        """
        if isinstance(value, str) and value in self._allowed:
            return self._enum_class(value)
        allowed = ", ".join(repr(item) for item in self._allowed)
        raise ValueError(f"Input should be one of {allowed}")


__all__ = ["DeclaredMember", "TolerantStrEnum"]
