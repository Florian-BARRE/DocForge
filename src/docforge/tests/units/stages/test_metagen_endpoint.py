# ====== Code Summary ======
# Where a metadata stage keeps its endpoint and key. The metagen prep node has no form in the studio
# (its family offers no selectable node), so an endpoint stored on it could never get its key: the
# 0.33.0 ``albert`` preset put Albert's URL there and preflight failed with a 401 even once the chain
# had its key. Locked here: no preset nor re-enabled stage stores an endpoint on a node the palette
# cannot show, a 0.33.0 blob reads back with its keyless endpoint on the editable chain head (and is
# stored that way once the key is set), and a stored key never changes place.

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.build.blob import ActionNodeBlob, ForEachNodeBlob, GroupNodeBlob
from shared_libs.pipelines.ingest import IngestPipeline
from shared_libs.pipelines.ingest.stages import (
    ALBERT_BASE_URL,
    ChainStep,
    EnableStage,
    IngestAssembler,
    SetChain,
    StageCompiler,
    StageKey,
    StateReader,
    albert_state,
)
from shared_libs.pipelines.ingest.stages.handlers.placeholders import PlaceholderEndpointNotices
from shared_libs.pipelines.ingest.stages.state import ChainSpec
from shared_libs.pipelines.nodes.openai_compat import EndpointReachability
from shared_libs.pipelines.reachability.sweep import ReachabilitySweep

_KEY = "sk-test-albert-key"  # gitleaks:allow
_METAGEN_STAGES = {StageKey.METAGEN_CHUNK: "metachunk", StageKey.METAGEN_DOCUMENT: "metadoc"}
_PREPS = ("meta_chunk_prep", "meta_doc_prep")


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


def _hidden_endpoints(blob: GroupNodeBlob) -> list[str]:
    """The nodes holding an endpoint while the palette offers no form for their kind."""
    described = {
        (family.family, card.kind)
        for family in IngestPipeline.palette().families
        for card in family.nodes
    }
    return [
        node.id
        for node in _action_nodes(blob)
        if node.config.get("base_url") and (node.family, node.kind) not in described
    ]


def _legacy_albert_blob() -> GroupNodeBlob:
    """The blob the 0.33.0 ``albert`` preset stored: Albert's endpoint on each keyless prep."""
    state = albert_state()
    prep = {"base_url": ALBERT_BASE_URL, "api_key": "", "model": "openweight-medium"}
    quota_only = {"quota": {"mode": "headers", "minute_token_limit": 128_000}}
    for scope in ("metachunk", "metadoc"):
        setattr(state, f"{scope}_config", dict(prep))
        setattr(
            state,
            f"{scope}_chain",
            ChainSpec(
                family="structgen",
                steps=[ChainStep(kind="openai_compatible", config=dict(quota_only))],
            ),
        )
    return IngestAssembler.assemble(state)


def _node(blob: GroupNodeBlob, node_id: str) -> ActionNodeBlob:
    """One root action node of a blob, by id."""
    return next(node for node in blob.nodes if node.id == node_id)


def _head(blob: GroupNodeBlob, prep_id: str) -> ActionNodeBlob:
    """The structgen chain head (``gen_0``) of the loop a metagen prep feeds."""
    loop = next(
        node
        for node in blob.nodes
        if isinstance(node, ForEachNodeBlob) and getattr(node.over, "node_id", None) == prep_id
    )
    return next(node for node in loop.body.nodes if node.id == "gen_0")


def _with_typed_key(blob: GroupNodeBlob) -> GroupNodeBlob:
    """The blob after the user types the key on each metadata stage's gen_0 in the studio."""
    compiler = StageCompiler()
    for stage, scope in _METAGEN_STAGES.items():
        head = getattr(StateReader.read(blob), f"{scope}_chain").steps[0]
        typed = ChainStep(kind=head.kind, config={**head.config, "api_key": _KEY})
        blob, _ = compiler.apply(blob, SetChain(stage=stage, steps=[typed]))
    return blob


@pytest.mark.parametrize("preset", [preset.name for preset in IngestPipeline.presets()])
def test_no_preset_stores_an_endpoint_the_studio_cannot_show(preset: str) -> None:
    """Every node a preset gives an endpoint (and so a key) has a form in the studio."""
    assert _hidden_endpoints(IngestPipeline.preset_blob(preset)) == []


@pytest.mark.parametrize("stage", list(_METAGEN_STAGES))
def test_a_re_enabled_metadata_stage_keeps_its_endpoint_editable(stage: str) -> None:
    """Turning a metadata stage on restores the stock endpoint on its chain head, not its prep."""
    blob, _ = StageCompiler().apply(
        IngestPipeline.preset_blob("standard"), EnableStage(stage=stage)
    )
    assert _hidden_endpoints(blob) == []


def test_albert_metadata_endpoint_sits_on_the_chain_head() -> None:
    """The Albert preset pins the metadata endpoint, its empty key and its quota on gen_0."""
    blob = IngestPipeline.preset_blob("albert")
    for prep_id in _PREPS:
        assert _node(blob, prep_id).config["base_url"] == ""
        head = _head(blob, prep_id).config
        assert head["base_url"] == ALBERT_BASE_URL and head["api_key"] == ""
        assert head["model"] == "openweight-medium" and head["quota"]["mode"] == "headers"


def test_a_0_33_0_albert_blob_reads_its_endpoint_on_the_chain_head() -> None:
    """A stored 0.33.0 blob shows its keyless Albert endpoint on the head the studio edits."""
    state = StateReader.read(_legacy_albert_blob())
    for config, chain in (
        (state.metachunk_config, state.metachunk_chain),
        (state.metadoc_config, state.metadoc_chain),
    ):
        assert config["base_url"] == "" and config["model"] == "" and "api_key" not in config
        head = chain.steps[0].config
        assert head["base_url"] == ALBERT_BASE_URL and head["model"] == "openweight-medium"
        assert head["quota"]["mode"] == "headers"


def test_setting_the_key_in_the_studio_stores_it_where_the_call_uses_it() -> None:
    """The key typed on gen_0 of a 0.33.0 blob is stored there; the prep keeps no endpoint to probe."""
    blob = _with_typed_key(_legacy_albert_blob())
    for prep_id in _PREPS:
        assert _node(blob, prep_id).config.get("base_url") == ""
        assert not _node(blob, prep_id).config.get("api_key")
        head = _head(blob, prep_id).config
        assert head["base_url"] == ALBERT_BASE_URL and head["api_key"] == _KEY


def test_a_keyed_prep_endpoint_never_moves() -> None:
    """A prep that holds its own key keeps it and its endpoint: a secret never changes place."""
    blob = _legacy_albert_blob()
    _node(blob, "meta_chunk_prep").config["api_key"] = _KEY
    state = StateReader.read(blob)
    assert state.metachunk_config["base_url"] == ALBERT_BASE_URL
    assert state.metachunk_config["api_key"] == _KEY
    assert "base_url" not in state.metachunk_chain.steps[0].config


def test_a_target_with_its_own_endpoint_blocks_the_lift() -> None:
    """A pinned head would override a per-field target's endpoint, so such a prep is left alone."""
    blob = _legacy_albert_blob()
    _node(blob, "meta_doc_prep").config["targets"] = [
        {"field": "title", "base_url": "http://other:8000/v1", "api_key": ""}
    ]
    state = StateReader.read(blob)
    assert state.metadoc_config["base_url"] == ALBERT_BASE_URL
    assert "base_url" not in state.metadoc_chain.steps[0].config


def test_a_prep_without_endpoint_is_flagged_only_when_its_chain_head_has_none() -> None:
    """The Albert prep raises no "no endpoint" notice; a scope with no endpoint anywhere still does."""
    notices: list[str] = []
    PlaceholderEndpointNotices.warn(IngestPipeline.preset_blob("albert"), notices)
    assert not any("_prep" in notice for notice in notices)

    blob = IngestPipeline.preset_blob("albert")
    _head(blob, "meta_doc_prep").config.pop("base_url")
    notices = []
    PlaceholderEndpointNotices.warn(blob, notices)
    assert any("'meta_doc_prep' has no endpoint set" in notice for notice in notices)
    assert not any("meta_chunk_prep" in notice for notice in notices)


async def test_preflight_dials_albert_with_the_key_typed_in_the_studio(monkeypatch) -> None:
    """Once gen_0 has its key, the metadata probes reach Albert with it; no keyless prep is dialled."""
    probes: list[tuple[str, str]] = []

    async def record(node_kind: str, base_url: str, api_key: str = "", **_: object) -> None:
        probes.append((base_url, api_key))

    monkeypatch.setattr(EndpointReachability, "check", staticmethod(record))
    blob = _with_typed_key(_legacy_albert_blob())
    await ReachabilitySweep().sweep(PipelineBuilder().build(blob), "ingest")
    keyed = [probe for probe in probes if probe == (ALBERT_BASE_URL, _KEY)]
    assert len(keyed) == 2  # one per metadata scope, from its gen_0
    # The figure nodes still carry the empty key (typed elsewhere); nothing else dials Albert.
    assert {key for url, key in probes if url == ALBERT_BASE_URL} == {_KEY, ""}
    assert len([p for p in probes if p == (ALBERT_BASE_URL, "")]) == 4  # classify + 3 VLM chains
