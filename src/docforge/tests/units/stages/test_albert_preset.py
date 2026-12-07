# ====== Code Summary ======
# The ``albert`` creation preset: every provider-hosted node it writes points at Albert API's model
# ALIASES with quota-aware calls, the hosted stages are on (an off stage is not stored, so it could not
# keep the endpoint), the key is empty and flagged at edit time, never a placeholder. The stock presets
# keep their own endpoints: adding this one changes none of them.

# ====== Internal Project Imports ======
from shared_libs.pipelines.ingest import IngestPipeline
from shared_libs.pipelines.ingest.stages import ALBERT_BASE_URL, StateReader, albert_state
from shared_libs.pipelines.ingest.stages.handlers.placeholders import PlaceholderEndpointNotices


def _configs(blob: dict) -> list[dict]:
    """Every node config of a dumped blob, ForEach bodies and sub-groups included."""
    found: list[dict] = []
    for node in blob.get("nodes", []):
        if isinstance(node.get("config"), dict):
            found.append(node["config"])
        for key in ("body", "nodes"):
            nested = node.get(key)
            if isinstance(nested, dict):
                found.extend(_configs(nested))
            elif isinstance(nested, list):
                found.extend(_configs({"nodes": nested}))
    return found


def test_albert_state_points_every_hosted_call_at_an_alias() -> None:
    """VLM chains and metagen on openweight-medium, the classifier on openweight-small, all quota-aware."""
    state = albert_state()
    assert state.classify_config["model"] == "openweight-small"
    assert state.classify_config["base_url"] == ALBERT_BASE_URL
    for slot in ("photo_vlm", "chart_vlm", "diagram_vlm"):
        config = state.chains[slot].steps[0].config
        assert config["base_url"] == ALBERT_BASE_URL
        assert config["model"] == "openweight-medium"
        assert config["quota"] == {"mode": "headers", "minute_token_limit": 128_000}
        assert config["system_prompt"]  # the stock prompt is kept
    for chain in (state.metachunk_chain, state.metadoc_chain):
        head = chain.steps[0].config  # the metadata endpoint sits on the editable chain head
        assert head["base_url"] == ALBERT_BASE_URL and head["model"] == "openweight-medium"
        assert head["quota"]["mode"] == "headers"
    assert [step.kind for step in state.chains["scanned_text_ocr"].steps] == ["rapidocr"]


def test_albert_blob_stores_the_aliases_and_flags_the_empty_key() -> None:
    """The stored blob keeps Albert's endpoint on every hosted node; the empty key is flagged."""
    blob = IngestPipeline.preset_blob("albert")
    configs = _configs(blob.model_dump(mode="json"))
    hosted = [c for c in configs if c.get("base_url") == ALBERT_BASE_URL]
    assert {c["model"] for c in hosted} == {"openweight-medium", "openweight-small"}
    assert all(c["api_key"] == "" for c in hosted)  # never a placeholder key
    assert "SET_ME" not in repr(configs) and "vlm:8000" not in repr(configs)
    notices: list[str] = []
    PlaceholderEndpointNotices.warn(blob, notices)
    assert notices and all("no api_key" in notice for notice in notices)


def test_albert_view_shows_the_hosted_stages_on() -> None:
    """Read back, the blob is the Albert state: hosted stages on, aliases kept (round trip)."""
    state = StateReader.read(IngestPipeline.preset_blob("albert"))
    assert state.enrich_on and state.metachunk_on and state.metadoc_on
    assert state.classify_config["model"] == "openweight-small"
    assert state.chains["photo_vlm"].steps[0].config["model"] == "openweight-medium"
    assert state.metadoc_chain.steps[0].config["model"] == "openweight-medium"


def test_stock_presets_keep_their_endpoints() -> None:
    """The existing presets never point at Albert: the new preset changes none of their addresses."""
    for preset in IngestPipeline.presets():
        if preset.name == "albert":
            continue
        assert "albert" not in repr(IngestPipeline.preset_blob(preset.name).model_dump(mode="json"))
