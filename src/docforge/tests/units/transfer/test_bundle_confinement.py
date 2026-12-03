# ====== Code Summary ======
# BundleReader confinement: a forged manifest must not make the worker read outside the extracted
# bundle. A path that walks out (absolute, ``..``, a symlink) or names something other than a regular
# file is refused before any byte is hashed, the checksum error never echoes the computed digest (no
# oracle on the worker's own files), and a blob hash that is not a sha256 hex digest is refused.

import hashlib
import json
import os
import pathlib

import pytest
from collection_transfer import BundleReader, BundleValidationError
from collection_transfer.manifest import CURRENT_FORMAT_VERSION


def _bundle_listing(root: pathlib.Path, path: str, sha256: str = "0" * 64) -> pathlib.Path:
    """Lay a bundle whose manifest lists a single file at ``path`` (the forged entry)."""
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "format_version": CURRENT_FORMAT_VERSION,
        "docforge_version": "test",
        "created_at": "2026-01-01T00:00:00+00:00",
        "collection": {"id": "c", "name": "n"},
        "dense_dim": 0,
        "files": [{"path": path, "sha256": sha256, "size_bytes": 1}],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    return root


def _outside_secret(tmp_path: pathlib.Path) -> pathlib.Path:
    """A worker-local file that lives OUTSIDE the bundle tree."""
    secret = tmp_path / "outside" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text("worker-local secret", "utf-8")
    return secret


def test_absolute_manifest_path_is_refused_without_hashing(tmp_path) -> None:
    secret = _outside_secret(tmp_path)
    digest = hashlib.sha256(secret.read_bytes()).hexdigest()
    root = _bundle_listing(tmp_path / "bundle", str(secret))

    with pytest.raises(BundleValidationError, match="outside the bundle") as caught:
        BundleReader(root).validate()

    assert digest not in str(caught.value)


def test_parent_walking_manifest_path_is_refused(tmp_path) -> None:
    _outside_secret(tmp_path)
    root = _bundle_listing(tmp_path / "bundle", "../outside/secret.txt")

    with pytest.raises(BundleValidationError, match="outside the bundle"):
        BundleReader(root).validate()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlink_escaping_the_bundle_is_refused(tmp_path) -> None:
    secret = _outside_secret(tmp_path)
    root = _bundle_listing(tmp_path / "bundle", "postgres/documents.jsonl")
    (root / "postgres").mkdir()
    (root / "postgres" / "documents.jsonl").symlink_to(secret)

    with pytest.raises(BundleValidationError, match="outside the bundle"):
        BundleReader(root).validate()


def test_a_directory_listed_as_a_file_is_refused(tmp_path) -> None:
    root = _bundle_listing(tmp_path / "bundle", "postgres")
    (root / "postgres").mkdir()

    with pytest.raises(BundleValidationError, match="missing file postgres"):
        BundleReader(root).validate()


def test_checksum_mismatch_does_not_echo_the_computed_digest(tmp_path) -> None:
    root = _bundle_listing(tmp_path / "bundle", "postgres/documents.jsonl")
    (root / "postgres").mkdir()
    data = b'{"id": "doc-1"}\n'
    (root / "postgres" / "documents.jsonl").write_bytes(data)

    with pytest.raises(BundleValidationError, match="checksum mismatch") as caught:
        BundleReader(root).validate()

    assert hashlib.sha256(data).hexdigest() not in str(caught.value)


def test_a_file_inside_the_bundle_still_validates(tmp_path) -> None:
    data = b'{"id": "doc-1"}\n'
    root = _bundle_listing(
        tmp_path / "bundle", "postgres/documents.jsonl", hashlib.sha256(data).hexdigest()
    )
    (root / "postgres").mkdir()
    (root / "postgres" / "documents.jsonl").write_bytes(data)

    manifest = BundleReader(root).validate()

    assert manifest.files[0].path == "postgres/documents.jsonl"


@pytest.mark.parametrize("content_hash", ["../../outside/secret.txt", "ABC", "0" * 63, "g" * 64])
def test_read_blob_refuses_a_hash_that_is_not_a_sha256_digest(tmp_path, content_hash) -> None:
    _outside_secret(tmp_path)
    root = _bundle_listing(tmp_path / "bundle", "manifest.json")

    with pytest.raises(BundleValidationError, match="not a sha256 hex digest"):
        BundleReader(root).read_blob(content_hash)
