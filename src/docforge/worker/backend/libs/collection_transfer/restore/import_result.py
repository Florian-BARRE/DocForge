# ====== Code Summary ======
# The import's public outcome types: ImportResult (the new collection and its restored counts),
# CollectionImportError (a bundle that cannot be imported: unsupported version, missing data, restore
# failure) and ProgressFn, the optional ``(stage, percent)`` callback every restore step reports to.

# ====== Standard Library Imports ======
import uuid
from collections.abc import Callable
from dataclasses import dataclass

ProgressFn = Callable[[str, int], None]


@dataclass(slots=True)
class ImportResult:
    """The outcome of a successful import — the new collection and its restored counts."""

    collection_id: uuid.UUID
    collection_name: str
    counts: dict[str, int]


class CollectionImportError(Exception):
    """Raised when a bundle cannot be imported (unsupported version, missing data, restore failure)."""


__all__ = ["CollectionImportError", "ImportResult", "ProgressFn"]
