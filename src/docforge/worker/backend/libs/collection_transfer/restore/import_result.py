# ====== Code Summary ======
# The import's public outcome types: ImportResult (the new collection, its restored counts and the
# provider secrets to re-enter), CollectionImportError (a bundle that cannot be imported: unsupported
# version, missing data, restore failure), ProgressFn, the optional ``(stage, percent)`` callback every
# restore step reports to, and CreatedFn, the optional hook told the new collection's id the moment it
# exists (so a hard-killed import leaves a collection the reaper can find and roll back).

# ====== Standard Library Imports ======
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

ProgressFn = Callable[[str, int], None]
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


__all__ = ["CollectionImportError", "CreatedFn", "ImportResult", "ProgressFn"]
