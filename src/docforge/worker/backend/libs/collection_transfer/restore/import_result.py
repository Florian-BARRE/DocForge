# ====== Code Summary ======
# The import's public outcome types: ImportResult (the new collection, its restored counts and the
# provider secrets to re-enter), CollectionImportError (a bundle that cannot be imported: unsupported
# version, missing data, restore failure), ProgressFn, the optional ``(stage, percent)`` callback every
# restore step reports to, and CreatedFn, the optional hook told the new collection's id the moment it
# exists (so an import that never finishes still names the collection it left), and
# INCOMPLETE_IMPORT_TAG, the tag an imported collection carries until its transfer is DONE.

# ====== Standard Library Imports ======
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

ProgressFn = Callable[[str, int], None]

# The tag an imported collection carries until its transfer is DONE: an interrupted import (a
# cancellation, an arq timeout, a hard kill) keeps its incomplete collection, and this tag is what
# identifies it on the collection list and through the API.
INCOMPLETE_IMPORT_TAG = "incomplete-import"
CreatedFn = Callable[[uuid.UUID], Awaitable[None]]


@dataclass(slots=True)
class ImportResult:
    """The outcome of a successful import — the new collection, its counts, the keys to re-enter.

    ``secrets_to_reenter`` names every provider secret the bundle carried as a redaction marker: it
    was imported blank (no key), and the collection's pipeline or search calls that provider only once
    the key is entered again.
    """

    collection_id: uuid.UUID
    collection_name: str
    counts: dict[str, int]
    secrets_to_reenter: list[str] = field(default_factory=list)


class CollectionImportError(Exception):
    """Raised when a bundle cannot be imported (unsupported version, missing data, restore failure)."""


__all__ = [
    "INCOMPLETE_IMPORT_TAG",
    "CollectionImportError",
    "CreatedFn",
    "ImportResult",
    "ProgressFn",
]
