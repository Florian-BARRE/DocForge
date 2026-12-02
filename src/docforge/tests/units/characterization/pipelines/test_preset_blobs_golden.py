# ====== Code Summary ======
# Characterization of the WHOLE stored blob of every stock preset — every ingest preset and every search
# preset, as ``<Facade>.preset_blob(name).model_dump(mode="json")`` returns it (the blob a collection
# created from that preset stores). test_default_graph_golden.py pins only the graph TOPOLOGY and
# tests/units/stages/test_default_blob_golden.py only the default ingest blob; this golden adds every
# node CONFIG of every preset: the provider base URLs a preset writes (``http://bge_server:80``,
# ``http://gotenberg:3000``), timeouts, retry knobs, model names, thresholds. A change to a stock
# default address or knob therefore fails here. A drifted golden is a behaviour decision to review (see
# support/golden_file.py), never a test to fix: only the change that means to alter a preset
# regenerates it, and says so.

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.ingest import IngestPipeline
from shared_libs.pipelines.search import SearchPipeline

# ====== Local Project Imports ======
from .support.golden_file import GoldenFile

PRESET_GOLDEN = GoldenFile("preset_blobs.json")

FACADES = {"ingest": IngestPipeline, "search": SearchPipeline}
PRESETS = [
    (facade_name, preset.name)
    for facade_name, facade in FACADES.items()
    for preset in facade.presets()
]


def test_every_preset_has_a_golden() -> None:
    """The preset catalogue itself is pinned: a preset added or removed must show up here."""
    PRESET_GOLDEN.check("catalogue", [f"{facade}.{preset}" for facade, preset in PRESETS])


@pytest.mark.parametrize(("facade_name", "preset"), PRESETS, ids=[f"{f}.{p}" for f, p in PRESETS])
def test_preset_blob_matches_its_golden(facade_name: str, preset: str) -> None:
    blob = FACADES[facade_name].preset_blob(preset).model_dump(mode="json")
    PRESET_GOLDEN.check(f"{facade_name}.{preset}", blob)


@pytest.mark.parametrize("facade_name", list(FACADES))
def test_default_blob_equals_its_golden_presets(facade_name: str) -> None:
    """Which named presets ``default_blob()`` (what a collection created without one stores) equals."""
    facade = FACADES[facade_name]
    default = facade.default_blob().model_dump(mode="json")
    matching = [
        preset.name
        for preset in facade.presets()
        if facade.preset_blob(preset.name).model_dump(mode="json") == default
    ]
    PRESET_GOLDEN.check(f"{facade_name}.default_blob_equals", matching)
