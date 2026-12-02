# ====== Code Summary ======
# The stage VIEW/READ layer: the default blob's canonical shape, the full 12-stage catalog,
# and the compiler's dependency-cascade correctness (enrich requires render).
#
# Sections 1, 2, 4a, 4b of the scratchpad's test_stage_layer.py — the only sections not already
# covered elsewhere (5-8 are in test_providers.py/test_chains.py/test_stack.py; section 9, the
# HTTP endpoints, belongs to tests/units/api/test_stage_endpoints.py). See
# [[port-scratchpad-gap-plan]] and [[stage-combinatorics-strategy]].
#
# Reuses the session-level ``builder``/``validator``/``compiler`` fixtures from
# ``tests/units/conftest.py`` — no local redefinition needed.

from shared_libs.pipelines.base import FromNode
from shared_libs.pipelines.ingest import IngestPipeline
from shared_libs.pipelines.ingest.stages import (
    DisableStage,
    EnableStage,
    SetStageConfig,
    StageViewer,
    StateReader,
)

# The provider-hosted stages (enrich, metagen_chunk, metagen_document) ship OFF by default, so their
# nodes (extract/per_figure/apply, meta_chunk_*, meta_doc_*) are absent from the stock blob until a
# user opts in. render (figures) stays on — it is local.
EXPECTED_TOP_LEVEL_IDS = [
    "probe",
    "admit",
    "convert",
    "pdf_probe",
    "address",
    "parse",
    "language",
    "figures",
    "chunk",
    "ctx_meta",
    "ctx_breadcrumb",
    "embed",
    "bundle",
]

# The stages ON in the stock blob (the reachable, zero-config core). enrich + both metagen stages
# ship disabled (provider-hosted, opt-in).
DEFAULT_ENABLED_STAGES = {
    "intake",
    "convert",
    "parse",
    "language",
    "render",
    "chunk",
    "contextualize",
    "embed",
    "deliver",
}
DEFAULT_DISABLED_STAGES = {"enrich", "metagen_chunk", "metagen_document"}

EXPECTED_STAGE_ORDER = [
    "intake",
    "convert",
    "parse",
    "language",
    "render",
    "enrich",
    "chunk",
    "contextualize",
    "metagen_chunk",
    "metagen_document",
    "embed",
    "deliver",
]


def _view(blob, builder, validator):
    """Stage view of a blob, keyed by stage key (mirrors the scratchpad's ``view`` helper)."""
    return {stage.key: stage for stage in StageViewer.catalog(StateReader.read(blob)).stages}


def test_default_blob_has_the_canonical_top_level_node_ids_and_zero_issues(
    builder, validator
) -> None:
    default = IngestPipeline.default_blob()
    top_ids = [node.id for node in default.nodes]
    assert top_ids == EXPECTED_TOP_LEVEL_IDS
    issues = validator.validate(builder.build(default))
    assert issues == [], issues


def test_stage_catalog_lists_all_twelve_stages_in_run_order_with_provider_stages_off(
    builder, validator
) -> None:
    """The catalog always lists all twelve stages in run order (disabled ones stay visible/greyed);
    only the reachable core ships enabled — the provider-hosted stages default off (opt-in)."""
    default = IngestPipeline.default_blob()
    keys = [stage.key for stage in StageViewer.catalog(StateReader.read(default)).stages]
    assert keys == EXPECTED_STAGE_ORDER
    stages = _view(default, builder, validator)
    enabled = {key for key, stage in stages.items() if stage.enabled}
    assert enabled == DEFAULT_ENABLED_STAGES
    assert {key for key, stage in stages.items() if not stage.enabled} == DEFAULT_DISABLED_STAGES


def test_stage_catalog_flags_removable_and_available_providers(builder, validator) -> None:
    default = IngestPipeline.default_blob()
    stages = _view(default, builder, validator)
    # Provider stages carry their kind + the family's choices.
    assert stages["chunk"].provider == "structure_aware"
    assert "fixed_size" in stages["chunk"].available
    assert stages["embed"].provider == "dense_sparse"
    # Legacy single-provider kinds stay registered but are never offered.
    assert "dense_sparse" in stages["embed"].available
    assert not {"bge_server", "openai_compatible"} & set(stages["embed"].available)
    assert stages["embed"].removable is True
    # The embed node's two independent provider slots, both on the in-stack bge_server.
    slots = {slot.slot: slot for slot in stages["embed"].slots}
    assert set(slots) == {"dense", "sparse"}
    assert slots["dense"].provider == slots["sparse"].provider == "bge_server"
    assert "openai_compatible" in slots["dense"].available
    assert "bm25_local" in slots["sparse"].available
    assert "bm25_local" not in slots["dense"].available
    assert set(slots["sparse"].config_schemas) == set(slots["sparse"].available)
    # Mandatory stages are never removable.
    assert stages["intake"].removable is False
    assert stages["parse"].removable is False


def test_convert_stage_is_a_visible_editable_converter_step(builder, validator) -> None:
    """The conversion node is surfaced as its own always-on stage card whose schema-driven config
    exposes the gotenberg base_url (the auth fields render from the same converter node schema)."""
    default = IngestPipeline.default_blob()
    stages = _view(default, builder, validator)
    convert = stages["convert"]
    # Always on (structural), editable via the schema-driven config form (toggle face → SchemaForm).
    assert convert.kind == "toggle"
    assert convert.removable is False
    assert convert.enabled is True
    assert convert.family == "converter"
    # The stock endpoint is surfaced so the base_url (and the optional basic-auth) are editable.
    assert convert.config == {"base_url": "http://gotenberg:3000"}


def test_editing_the_convert_config_round_trips_the_remote_gotenberg_auth(
    builder, validator, compiler
) -> None:
    """A set_config on the convert stage lands on the intake ``convert`` node, so a remote Gotenberg
    base_url + basic-auth persists in the blob and re-reads through the stage view."""
    default = IngestPipeline.default_blob()
    new_config = {
        "base_url": "https://gotenberg.remote:3000",
        "username": "forge",
        "password": "s3cr3t",
    }
    edited, notices = compiler.apply(
        default, SetStageConfig(stage="convert", node=None, config=new_config)
    )

    # 1. The graph still builds clean and the convert node carries the new config verbatim.
    assert validator.validate(builder.build(edited)) == []
    convert_node = next(n for n in edited.nodes if n.id == "convert")
    assert convert_node.config == new_config
    # 2. The stage view re-reads the edited config (the auth is visible for the next edit).
    assert _view(edited, builder, validator)["convert"].config == new_config


def test_disable_enrich_alone_rebinds_chunk_ir_to_render_with_no_render_notice(
    builder, validator, compiler
) -> None:
    """Disabling enrich (render stays on) must rebind chunk.ir to render's output, cleanly,
    and must NEVER mention render in its notices — the two toggles are independent here."""
    default = IngestPipeline.default_blob()
    off_enrich, enrich_notices = compiler.apply(default, DisableStage(stage="enrich"))

    issues = validator.validate(builder.build(off_enrich))
    assert issues == [], issues
    assert not any(n.id in ("extract", "per_figure", "apply") for n in off_enrich.nodes)
    assert off_enrich.bindings["chunk"]["ir"] == FromNode(node_id="figures", field_name="ir")
    assert _view(off_enrich, builder, validator)["enrich"].enabled is False
    assert not any("render" in note for note in enrich_notices), enrich_notices


def test_disable_render_cascades_enrich_off_with_a_notice_and_falls_back_to_language(
    builder, validator, compiler
) -> None:
    """Disabling render must cascade-disable enrich (enrich `requires` render) — WITH a notice —
    and chunk.ir must fall back to language.ir (the nearest still-enabled IR producer, since the
    language stage ships on); bundle.pages becomes unbound.

    enrich ships OFF by default, so enable it first to exercise the render→enrich cascade."""
    default, _ = compiler.apply(IngestPipeline.default_blob(), EnableStage(stage="enrich"))
    off_render, render_notices = compiler.apply(default, DisableStage(stage="render"))

    issues = validator.validate(builder.build(off_render))
    assert issues == [], issues
    assert any("enrich" in note for note in render_notices), render_notices

    stages = _view(off_render, builder, validator)
    assert stages["enrich"].enabled is False
    assert stages["render"].enabled is False
    assert off_render.bindings["chunk"]["ir"] == FromNode(node_id="language", field_name="ir")
    assert "pages" not in off_render.bindings["bundle"], "no render -> bundle.pages unbound"


# Placeholder hosts / sentinels the stock template pre-fills on OFF stages — none may appear in the
# out-of-box EXECUTED graph, which is what makes preflight-on-by-default safe.
_UNREACHABLE_MARKERS = ("vlm:8000", "llm:8000", "SET_ME")


def _action_configs(blob):
    """Every action node's config in the graph, recursing into ForEach bodies."""
    for node in blob.nodes:
        body = getattr(node, "body", None)
        if body is not None:
            yield from _action_configs(body)
        config = getattr(node, "config", None)
        if config is not None:
            yield node.id, config


def test_enabling_a_provider_stage_warns_about_placeholder_endpoints(compiler) -> None:
    """Enabling enrich (its default chains still hold the template's vlm:8000 / SET_ME placeholders)
    must surface a notice at edit time, so the user wires a real endpoint before ingesting rather
    than discovering it from a failed job."""
    _, notices = compiler.apply(IngestPipeline.default_blob(), EnableStage(stage="enrich"))
    assert any("placeholder" in note for note in notices), notices


def test_provider_hosted_stages_off_by_default_carry_an_opt_in_note(builder, validator) -> None:
    """The greyed provider-hosted stages must read as an intentional opt-in, not as broken — their
    note names the reason (provider-hosted, no reachable default) and that ingestion works without
    them. Local disabled stages keep the plain 're-enable restores defaults' note."""
    stages = _view(IngestPipeline.default_blob(), builder, validator)
    for key in ("enrich", "metagen_chunk", "metagen_document"):
        note = stages[key].notes or ""
        assert "Provider-hosted" in note and "endpoint" in note, (key, note)
        assert "ingests without it" in note, (key, note)


def test_default_blob_is_preflight_clean_no_placeholder_endpoint_in_the_executed_graph() -> None:
    """The stock blob must carry NO placeholder/unset provider endpoint in any executed node — the
    provider-hosted stages ship OFF, so their pre-filled (unreachable) endpoints never enter the
    assembled graph. This is the invariant that makes WORKER_PREFLIGHT_ENABLED safe on by default."""
    for node_id, config in _action_configs(IngestPipeline.default_blob()):
        blob_text = repr(config)
        for marker in _UNREACHABLE_MARKERS:
            assert marker not in blob_text, f"'{marker}' leaked into executed node '{node_id}'"
