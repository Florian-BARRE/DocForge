# ====== Code Summary ======
# BundleReader — the read side of an extracted `.dcexport` tree. It loads and validates the manifest
# + collection contract, verifies every data file's sha256 against the manifest BEFORE any row is
# streamed (a tampered/truncated bundle fails fast, before a single write), then hands out streaming
# JSONL iterators (one row at a time, never a whole table in memory) and content-verified blob bytes
# (re-hash == filename). Validation and reads are separate so the importer can gate on validate()
# once, up front, then stream. Every path the manifest names, and every blob hash, is confined to the
# extracted tree (a regular file under the root): a forged manifest can neither make the worker hash a
# file of its own (an existence and checksum oracle) nor spin on a device such as /dev/zero.

# ====== Standard Library Imports ======
from __future__ import annotations

import hashlib
import json
import pathlib
import re
from collections.abc import Iterator
from typing import Any

# ====== Local Project Imports ======
from ..manifest import CollectionContractModel, ExportManifest, is_supported_version
from ..paths import BundlePaths

# A blob is addressed by its sha256: exactly 64 lowercase hex characters, nothing that could walk.
_CONTENT_HASH = re.compile(r"[0-9a-f]{64}")


class BundleValidationError(Exception):
    """Raised when a bundle is unreadable, unsupported, or fails a checksum — never a partial import."""


class BundleReader:
    """Reads + validates an extracted bundle tree, then streams its rows and blob bytes."""

    def __init__(self, root: pathlib.Path) -> None:
        """
        Args:
            root (pathlib.Path): The directory the bundle tar was extracted into.
        """
        self._root = root
        self._manifest: ExportManifest | None = None

    @property
    def manifest(self) -> ExportManifest:
        """The parsed manifest (call ``validate`` first)."""
        if self._manifest is None:
            raise BundleValidationError("manifest not loaded — call validate() first")
        return self._manifest

    def validate(self) -> ExportManifest:
        """
        Load the manifest, gate the format version, and verify every data file's sha256.

        Returns:
            ExportManifest: The validated manifest.

        Raises:
            BundleValidationError: On a missing/malformed manifest, an unsupported format version,
                a negative dense_dim, or any per-file checksum mismatch.
        """
        # 1. The manifest must exist, parse and be a version this build understands.
        manifest_path = self._root / BundlePaths.MANIFEST
        if not manifest_path.exists():
            raise BundleValidationError("bundle has no manifest.json")
        try:
            manifest = ExportManifest.model_validate_json(manifest_path.read_text("utf-8"))
        except Exception as exc:  # noqa: BLE001 — any parse/validation error is a bad bundle
            raise BundleValidationError(f"manifest.json is invalid: {exc}") from exc
        if not is_supported_version(manifest.format_version):
            raise BundleValidationError(
                f"unsupported bundle format_version {manifest.format_version}"
            )
        # dense_dim 0 is legal: a sparse-only collection has no dense vector. Whether the imported
        # embed config needs one is checked when the vector space is created.
        if manifest.dense_dim < 0:
            raise BundleValidationError("manifest carries a negative dense_dim")

        # 2. Every listed data file must be present and match its recorded checksum.
        #    The path is confined first, and the computed digest is never echoed back.
        for entry in manifest.files:
            path = self._confined_file(entry.path)
            if self._sha256_file(path) != entry.sha256:
                raise BundleValidationError(f"checksum mismatch for {entry.path}")
        self._manifest = manifest
        return manifest

    def read_collection(self) -> CollectionContractModel:
        """Parse collection.json into its typed contract model."""
        path = self._root / BundlePaths.COLLECTION
        if not path.exists():
            raise BundleValidationError("bundle has no collection.json")
        return CollectionContractModel.model_validate_json(path.read_text("utf-8"))

    def iter_rows(self, rel_path: str) -> Iterator[dict[str, Any]]:
        """Stream a JSONL data file row by row (absent file → no rows)."""
        path = self._root / rel_path
        if not path.exists():
            return
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    yield json.loads(line)

    def read_blob(self, content_hash: str) -> bytes:
        """Read a blob's bytes, verifying the content address (re-hash == filename)."""
        if not isinstance(content_hash, str) or not _CONTENT_HASH.fullmatch(content_hash):
            raise BundleValidationError("bundle names a blob whose hash is not a sha256 hex digest")
        path = self._root / BundlePaths.blob_path(content_hash)
        if not path.is_file():
            raise BundleValidationError(f"bundle is missing blob {content_hash}")
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != content_hash:
            raise BundleValidationError(
                f"blob content-address mismatch: file {content_hash} hashes to {digest}"
            )
        return data

    def _confined_file(self, rel_path: str) -> pathlib.Path:
        """
        Resolve a manifest path and require a regular file inside the extracted tree.

        Args:
            rel_path (str): The path as the manifest lists it (relative to the bundle root).

        Returns:
            pathlib.Path: The resolved file, safe to read.

        Raises:
            BundleValidationError: When the path is absolute, walks out of the root (``..`` or a
                symlink), or does not name a regular file (missing, a directory, a device).
        """
        root = self._root.resolve()
        path = (root / rel_path).resolve()
        if pathlib.PurePath(rel_path).is_absolute() or not path.is_relative_to(root):
            raise BundleValidationError(f"bundle lists a file outside the bundle: {rel_path}")
        if not path.is_file():
            raise BundleValidationError(f"bundle is missing file {rel_path}")
        return path

    @staticmethod
    def _sha256_file(path: pathlib.Path) -> str:
        """Compute a file's sha256 in bounded chunks (never load the whole file)."""
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        return hasher.hexdigest()


__all__ = ["BundleReader", "BundleValidationError"]
