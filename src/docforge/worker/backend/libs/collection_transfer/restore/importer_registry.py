# ====== Code Summary ======
# The importer registry keyed on format_version — the version-dispatch seam a future V2 migrator slots
# into: get_importer resolves the importer class that reads a bundle's format version, or refuses it.

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import CollectionTransferFacade

# ====== Local Project Imports ======
from ..bundle import BundleReader
from ..manifest import is_supported_version
from .import_result import CollectionImportError, CreatedFn, ProgressFn
from .importer import CollectionImporterV1

# The importer registry — format_version → the class that reads it. A V2 adds its entry + migrator.
_IMPORTERS: dict[int, type[CollectionImporterV1]] = {1: CollectionImporterV1}


def get_importer(
    format_version: int,
    facade: CollectionTransferFacade,
    reader: BundleReader,
    *,
    progress: ProgressFn | None = None,
    on_created: CreatedFn | None = None,
) -> CollectionImporterV1:
    """
    Resolve the importer for a bundle's format version (the version-dispatch seam).

    Args:
        format_version (int): The manifest's format version.
        facade (CollectionTransferFacade): The store gateway.
        reader (BundleReader): The validated bundle reader.
        progress (ProgressFn | None): Optional progress callback.
        on_created (CreatedFn | None): Optional hook told the new collection's id once it exists.

    Returns:
        CollectionImporterV1: The importer that can read this version.

    Raises:
        CollectionImportError: When no importer is registered for the version.
    """
    if not is_supported_version(format_version) or format_version not in _IMPORTERS:
        raise CollectionImportError(f"no importer for bundle format_version {format_version}")
    return _IMPORTERS[format_version](facade, reader, progress=progress, on_created=on_created)


__all__ = ["get_importer"]
