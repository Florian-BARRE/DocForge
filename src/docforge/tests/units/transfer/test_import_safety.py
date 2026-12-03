# ====== Code Summary ======
# CollectionImporterV1 safety around a real exported bundle:
#
#   * masked secrets — a bundle never carries a provider key, only the redaction marker; the import
#     stores the key blank (never the marker, which would be sent to the provider and shown like a
#     real key) and names every blanked secret in the result, for re-entry;
#   * interruption — the new collection's id is handed to ``on_created`` as soon as it exists, and a
#     cancellation (an arq timeout, a shutdown) rolls the half-built collection back, then propagates
#     unchanged.

import asyncio

import pytest
from collection_transfer import BundleReader, CollectionExporter
from collection_transfer.restore import CollectionImportError, CollectionImporterV1

from shared_libs.pipelines.secrets import MASK, BlobSecrets

from .conftest import COLLECTION_ID, FakeExportFacade, FakeImportFacade, make_collection


async def _bundle(export_facade: FakeExportFacade, tmp_path) -> BundleReader:
    """Produce a real bundle with the exporter, then a validated reader over its tree."""
    exporter = CollectionExporter(
        export_facade, docforge_version="test", created_at="2026-01-01T00:00:00+00:00"
    )
    await exporter.build(COLLECTION_ID, tmp_path / "bundle")
    reader = BundleReader(tmp_path / "bundle")
    reader.validate()
    return reader


def _node(blob: dict, node_id: str) -> dict:
    """The node of a pipeline blob with this id."""
    return next(node for node in blob["nodes"] if node["id"] == node_id)


async def test_masked_keys_are_imported_blank_and_listed(tmp_path) -> None:
    # The source holds real keys: a top-level one (converter basic auth) and a nested one (the
    # dense embed slot). The exporter masks both on the way out.
    source = make_collection()
    _node(source.pipeline, "convert")["config"]["password"] = "real-password"  # gitleaks:allow
    _node(source.pipeline, "embed")["config"]["dense"]["api_key"] = "sk-real-1234"  # gitleaks:allow
    export_facade = FakeExportFacade()

    async def _source(_collection_id):
        return source

    export_facade.get_collection = _source
    reader = await _bundle(export_facade, tmp_path)
    exported = reader.read_collection().pipeline
    assert _node(exported, "convert")["config"]["password"] == MASK
    facade = FakeImportFacade()

    result = await CollectionImporterV1(facade, reader).run()

    stored = facade.created.pipeline
    assert _node(stored, "convert")["config"]["password"] == ""
    assert _node(stored, "embed")["config"]["dense"]["api_key"] == ""
    assert not BlobSecrets.has_secrets(stored)
    assert result.secrets_to_reenter == [
        "pipeline.convert.password",
        "pipeline.embed.dense.api_key",
    ]


async def test_bundle_without_masked_keys_lists_nothing(tmp_path) -> None:
    reader = await _bundle(FakeExportFacade(), tmp_path)

    result = await CollectionImporterV1(FakeImportFacade(), reader).run()

    assert result.secrets_to_reenter == []


async def test_on_created_receives_the_new_collection_before_the_restore(tmp_path) -> None:
    reader = await _bundle(FakeExportFacade(), tmp_path)
    facade = FakeImportFacade()
    seen: list = []

    async def _on_created(collection_id) -> None:
        # Called once the collection exists, before a single row is restored.
        seen.append((collection_id, dict(facade.restored)))

    result = await CollectionImporterV1(facade, reader, on_created=_on_created).run()

    assert seen == [(result.collection_id, {})]


async def test_cancellation_rolls_back_the_new_collection_and_propagates(tmp_path) -> None:
    reader = await _bundle(FakeExportFacade(), tmp_path)
    facade = FakeImportFacade()

    async def _cancelled(*_args) -> None:
        raise asyncio.CancelledError  # an arq timeout lands mid-restore

    facade.upsert_points = _cancelled

    with pytest.raises(asyncio.CancelledError):
        await CollectionImporterV1(facade, reader).run()

    assert facade.created is not None
    assert facade.rolled_back == [facade.created.id]


async def test_a_failing_on_created_rolls_back_like_any_failure(tmp_path) -> None:
    reader = await _bundle(FakeExportFacade(), tmp_path)
    facade = FakeImportFacade()

    async def _on_created(_collection_id) -> None:
        raise RuntimeError("tracking row unreachable")

    with pytest.raises(CollectionImportError):
        await CollectionImporterV1(facade, reader, on_created=_on_created).run()

    assert facade.rolled_back == [facade.created.id]
