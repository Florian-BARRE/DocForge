# ====== Code Summary ======
# The max_failed_ratio stage knob: set on a metagen prep config (or a contextualize llm config) it
# flows into the stage's ForEach (blob and built node), survives compile → read → compile, defaults to
# None (only counted, never failing), and the prep config refuses a value outside [0, 1].

# ====== Third-Party Library Imports ======
import pytest
from pydantic import ValidationError

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ForEach
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.build.blob import ForEachNodeBlob
from shared_libs.pipelines.ingest.nodes.metagen.prep.config import MetagenPrepConfig
from shared_libs.pipelines.ingest.stages import IngestAssembler, StateReader, default_state
from shared_libs.pipelines.validation import GraphValidator

_ENDPOINT = {"base_url": "http://llm:8000/v1", "model": "m"}


def _loop(blob, loop_id: str) -> ForEachNodeBlob:
    return next(n for n in blob.nodes if isinstance(n, ForEachNodeBlob) and n.id == loop_id)


def _chunk_loop_id(blob) -> str:
    return next(
        n.id
        for n in blob.nodes
        if isinstance(n, ForEachNodeBlob) and n.over.node_id.startswith("meta_chunk")
    )


def test_the_knob_flows_into_the_foreach_and_round_trips() -> None:
    state = default_state().model_copy(
        update={"metachunk_on": True, "metachunk_config": {**_ENDPOINT, "max_failed_ratio": 0.2}}
    )

    blob = IngestAssembler.assemble(state)
    loop_id = _chunk_loop_id(blob)
    group = PipelineBuilder().build(blob)

    assert _loop(blob, loop_id).max_failed_ratio == 0.2
    built = next(c for c in group.children if c.id == loop_id)
    assert isinstance(built, ForEach) and built.max_failed_ratio == 0.2
    assert GraphValidator().validate(group) == []
    reassembled = IngestAssembler.assemble(StateReader.read(blob))
    assert _loop(reassembled, loop_id).max_failed_ratio == 0.2


def test_the_default_is_none() -> None:
    blob = IngestAssembler.assemble(default_state().model_copy(update={"metachunk_on": True}))

    assert _loop(blob, _chunk_loop_id(blob)).max_failed_ratio is None
    assert MetagenPrepConfig(**_ENDPOINT).max_failed_ratio is None


@pytest.mark.parametrize("bad", [-0.1, 1.5])
def test_the_prep_config_refuses_a_ratio_outside_zero_one(bad) -> None:
    with pytest.raises(ValidationError):
        MetagenPrepConfig(**_ENDPOINT, max_failed_ratio=bad)
