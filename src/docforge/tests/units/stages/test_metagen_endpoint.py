# ====== Code Summary ======
# The metadata stages' default endpoint and key, editable in the studio. The metagen prep node holds
# the stage's default endpoint (every request, fallback step and per-field target inherits it), but
# the palette does not offer it, so the 0.33.0 studio had no form for it: the ``albert`` preset's
# prep key could never be set and preflight failed with a 401. Locked here: the stage view carries
# the prep's schema, every endpoint a preset stores is editable (palette card or stage schema), a key
# set on the stage config is stored on the prep and probed with, and a hosted stage endpoint with an
# empty key carries a notice. No stored blob is rewritten: a 0.33.0 collection keeps its prep.

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.build.blob import ActionNodeBlob, ForEachNodeBlob, GroupNodeBlob
from shared_libs.pipelines.ingest import IngestPipeline
from shared_libs.pipelines.ingest.stages import (
    ALBERT_BASE_URL,
    SetStageConfig,
    StageCompiler,
    StageKey,
    StageViewer,
    StateReader,
)
from shared_libs.pipelines.nodes.openai_compat import EndpointReachability
from shared_libs.pipelines.reachability.sweep import ReachabilitySweep

_KEY = "sk-test-albert-key"  # gitleaks:allow
_METAGEN_STAGES = (StageKey.METAGEN_CHUNK, StageKey.METAGEN_DOCUMENT)
_PREP_OF = {StageKey.METAGEN_CHUNK: "meta_chunk_prep", StageKey.METAGEN_DOCUMENT: "meta_doc_prep"}


def _action_nodes(blob: GroupNodeBlob) -> list[ActionNodeBlob]:
    """Every action node of a blob, ForEach bodies and sub-groups included."""
    found: list[ActionNodeBlob] = []
    for node in blob.nodes:
        if isinstance(node, ActionNodeBlob):
            found.append(node)
        elif isinstance(node, ForEachNodeBlob):
            found.extend(_action_nodes(node.body))
        elif isinstance(node, GroupNodeBlob):
            found.extend(_action_nodes(node))
    return found


def _stages(blob: GroupNodeBlob) -> dict[str, object]:
    """The stage views of a blob, by key."""
    return {stage.key: stage for stage in StageViewer.catalog(StateReader.read(blob)).stages}


def _with_key(blob: GroupNodeBlob) -> GroupNodeBlob:
    """The blob after the user types the key in each metadata stage's own form (a merge edit)."""
    compiler = StageCompiler()
    for stage in _METAGEN_STAGES:
        blob, _ = compiler.apply(
            blob, SetStageConfig(stage=stage, config={"api_key": _KEY}, mode="merge")
        )
    return blob


@pytest.mark.parametrize("preset", [preset.name for preset in IngestPipeline.presets()])
def test_every_stored_endpoint_has_a_form_in_the_studio(preset: str) -> None:
    """A node holding an endpoint has a palette card, or its stage carries the node's schema."""
    blob = IngestPipeline.preset_blob(preset)
    described = {
        (family.family, card.kind)
        for family in IngestPipeline.palette().families
        for card in family.nodes
    }
    stage_schemas = {
        _PREP_OF[key]: stage.config_schema
        for key, stage in _stages(blob).items()
        if key in _PREP_OF
    }
    for node in _action_nodes(blob):
        if not node.config.get("base_url") or (node.family, node.kind) in described:
            continue
        schema = stage_schemas.get(node.id) or {}
        assert {"base_url", "api_key", "model"} <= set(schema.get("properties", {})), node.id


def test_only_the_metadata_stages_carry_their_own_schema() -> None:
    """The prep schema rides on the two metadata stages; every other stage keeps its palette card."""
    stages = _stages(IngestPipeline.preset_blob("albert"))
    for key, stage in stages.items():
        assert (stage.config_schema is not None) == (key in _METAGEN_STAGES), key


def test_an_albert_stage_without_key_says_so() -> None:
    """The albert metadata stages show their Albert endpoint and a notice that the key is empty."""
    stages = _stages(IngestPipeline.preset_blob("albert"))
    for key in _METAGEN_STAGES:
        assert stages[key].config["base_url"] == ALBERT_BASE_URL
        assert "API key is empty" in (stages[key].notes or "")


def test_the_key_typed_in_the_stage_form_lands_on_the_prep_and_clears_the_notice() -> None:
    """A merge edit of the stage config stores the key on the prep, keeps its endpoint, no notice."""
    blob = _with_key(IngestPipeline.preset_blob("albert"))
    for prep_id in _PREP_OF.values():
        prep = next(node for node in blob.nodes if node.id == prep_id)
        assert prep.config["base_url"] == ALBERT_BASE_URL and prep.config["api_key"] == _KEY
    stages = _stages(blob)
    assert all(stages[key].notes is None for key in _METAGEN_STAGES)


def test_an_in_stack_endpoint_without_key_has_no_key_notice() -> None:
    """Only a hosted (https) stage endpoint asks for a key: an in-stack http one needs none."""
    blob = IngestPipeline.preset_blob("albert")
    for prep_id in _PREP_OF.values():
        next(node for node in blob.nodes if node.id == prep_id).config["base_url"] = (
            "http://llm:8000/v1"
        )
    stages = _stages(blob)
    assert not any("API key is empty" in (stages[key].notes or "") for key in _METAGEN_STAGES)


async def test_preflight_probes_the_stage_endpoint_with_the_typed_key(monkeypatch) -> None:
    """Once the key is typed in the stage form, both metadata preps probe Albert with it."""
    probes: list[tuple[str, str, str]] = []

    async def record(node_kind: str, base_url: str, api_key: str = "", **_: object) -> None:
        probes.append((node_kind, base_url, api_key))

    monkeypatch.setattr(EndpointReachability, "check", staticmethod(record))
    blob = _with_key(IngestPipeline.preset_blob("albert"))
    await ReachabilitySweep().sweep(PipelineBuilder().build(blob), "ingest")
    preps = [probe for probe in probes if probe[0] in {"chunk_prep", "document_prep"}]
    assert sorted(kind for kind, _, _ in preps) == ["chunk_prep", "document_prep"]
    assert all(url == ALBERT_BASE_URL and key == _KEY for _, url, key in preps)
