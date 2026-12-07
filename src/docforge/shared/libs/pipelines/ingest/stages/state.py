# ====== Code Summary ======
# PipelineState — the internal, canonical model of an ingestion pipeline that sits BETWEEN the blob
# and the stage view. Every stage-level operation is "read blob → PipelineState → mutate → assemble
# blob", and the view is derived straight from a PipelineState: keeping the toggles, provider kinds,
# per-node configs, enrich chains and contextualize stack in one small model is what lets the
# compiler ALWAYS emit a coherent, correctly wired blob (the assembler owns the wiring once). This
# module also holds the DEFAULT state — the stock pipeline every new collection opens on — from
# which default_blob() is assembled, so the skeleton has exactly one definition.

# ====== Standard Library Imports ======
from typing import Literal

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, ConfigDict, Field

# ====== Local Project Imports ======
from .models import ChainSpec, ChainStep, StackMethod


class PipelineState(BaseModel):
    """
    The canonical state of an ingestion pipeline — enough to assemble its blob and derive its view.

    Attributes:
        intake_configs (dict): Config per fixed intake node id (convert base_url, admission policy…).
        parse_chain (ChainSpec): The parser as a scored fallback chain — a single provider is a
            1-step chain (its head is the selected parser).
        language_on (bool): Whether the document language-detection stage is enabled (default on).
        language_config (dict): The language node's config (mode auto/fixed + default_language).
        render_on (bool): Whether the figure-render stage is enabled.
        render_config (dict): The figure-render node's config.
        enrich_on (bool): Whether the per-figure enrichment stage is enabled.
        figure_enrich_mode (str): The enrich topology — ``classified`` classifies each figure then
            routes it by class (the stock behaviour), ``uniform`` drops the classifier and applies
            one treatment to every figure. Derived from the graph on read (a body with no classifier
            is ``uniform``); the assembler picks the ForEach body from it.
        uniform_treatment (str): In ``uniform`` mode, the single treatment every figure runs —
            ``ocr`` (read text) or ``vlm`` (describe the image with a vision model). Derived on read
            from the single chain's family.
        classify_config (dict): The figure-classifier node's config.
        chains (dict[str, ChainSpec]): The enrich chains, keyed by slot. In ``uniform`` mode only one
            slot is used — ``scanned_text_ocr`` (ocr treatment) or ``figure_describe_vlm`` (vlm).
        figure_concurrency (int): How many figures the per-figure enrich loop treats in parallel.
            Raising it parallelises the paid VLM/OCR calls for image-heavy docs; the bounded
            transient-retry inside each provider absorbs the extra 429 pressure. Defaults to 4.
        chunker_kind (str): The selected chunking method kind.
        chunker_config (dict): The chunker node's config.
        stack (list[StackMethod]): The ordered contextualize methods (empty = stage off).
        metachunk_on (bool): Whether chunk-scope metadata generation is enabled.
        metachunk_config (dict): The chunk-metagen PREP node's config (the default endpoint each
            emitted GenerationRequest carries + the call shape).
        metachunk_chain (ChainSpec): The chunk-metagen structgen fallback chain — a single provider
            is a 1-step chain. Non-scored: escalation is failure-only. Its trivial default is one
            openai_compatible step with an empty config, inheriting the per-request endpoint.
        metadoc_on (bool): Whether document-scope metadata generation is enabled.
        metadoc_config (dict): The document-metagen PREP node's config (default endpoint + shape).
        metadoc_chain (ChainSpec): The document-metagen structgen fallback chain (as above).
        embed_on (bool): Whether the embed stage is enabled.
        embed_chain (ChainSpec): The embedder as a fallback chain — a single provider is a 1-step
            chain of ``dense_sparse`` steps (each carries a dense and a sparse provider slot). Non-scored:
            escalation is failure-only.
    """

    model_config = ConfigDict(extra="forbid")

    intake_configs: dict[str, dict] = Field(default_factory=dict)
    parse_chain: ChainSpec = Field(
        default_factory=lambda: ChainSpec(family="parser", steps=[ChainStep(kind="docling")])
    )
    language_on: bool = True
    language_config: dict = Field(default_factory=dict)
    render_on: bool = True
    render_config: dict = Field(default_factory=dict)
    enrich_on: bool = True
    figure_enrich_mode: Literal["classified", "uniform"] = "classified"
    uniform_treatment: Literal["ocr", "vlm"] = "ocr"
    classify_config: dict = Field(default_factory=dict)
    chains: dict[str, ChainSpec] = Field(default_factory=dict)
    figure_concurrency: int = Field(default=4, ge=1)
    chunker_kind: str = "structure_aware"
    chunker_config: dict = Field(default_factory=dict)
    stack: list[StackMethod] = Field(default_factory=list)
    metachunk_on: bool = True
    metachunk_config: dict = Field(default_factory=dict)
    metachunk_chain: ChainSpec = Field(
        default_factory=lambda: ChainSpec(
            family="structgen", steps=[ChainStep(kind="openai_compatible")]
        )
    )
    metadoc_on: bool = True
    metadoc_config: dict = Field(default_factory=dict)
    metadoc_chain: ChainSpec = Field(
        default_factory=lambda: ChainSpec(
            family="structgen", steps=[ChainStep(kind="openai_compatible")]
        )
    )
    embed_on: bool = True
    embed_chain: ChainSpec = Field(
        default_factory=lambda: ChainSpec(family="embed", steps=[ChainStep(kind="dense_sparse")])
    )


# The default endpoints of the stock pipeline — compose-internal services, overridden per collection
# in the studio. Kept here (not scattered) so the default topology has one description.
_VLM_ENDPOINT = {"base_url": "http://vlm:8000/v1", "model": "qwen2.5-vl"}
_BGE_SLOT = {"kind": "bge_server", "base_url": "http://bge_server:80"}
_LLM_ENDPOINT = {"base_url": "http://llm:8000/v1", "model": "llm-default"}

# A metagen prep node has no form in the studio (its family offers no selectable node), so a preset
# gives it NO endpoint of its own: the stage's endpoint and key live on its structgen chain head, the
# field the studio edits. Blank fields are the explicit "no default endpoint" (the head pins it and
# its preflight probes it; the prep's own preflight skips a blank endpoint).
METAGEN_PREP_NO_ENDPOINT = {"base_url": "", "model": ""}


def _metagen_chain(config: dict) -> ChainSpec:
    """A metagen scope's one-step structgen chain, its head pinned to ``config``'s endpoint."""
    return ChainSpec(
        family="structgen", steps=[ChainStep(kind="openai_compatible", config=dict(config))]
    )


def default_state() -> PipelineState:
    """
    Build the stock pipeline state — the topology a new collection's editor opens on.

    ONLY the stages reachable with the shipped in-stack services are ON by default: intake/parse
    (docling), contextualize (local), and embed (bge_server). The provider-hosted stages — figure
    ENRICH (VLM) and chunk/document METAGEN (LLM) — ship **OFF**, with their recommended providers
    pre-filled but not executed, so a fresh collection ingests any document with ZERO external
    configuration. Enabling one is an explicit opt-in in the studio (flip the stage on + set its
    endpoint). This keeps the default preflight-clean: no placeholder endpoint is ever called until
    the user wires a real one.

    Returns:
        PipelineState: The default canonical state (assembled into default_blob()).
    """
    return PipelineState(
        # Provider-hosted stages ship OFF (no reachable default endpoint) — opt-in in the studio.
        enrich_on=False,
        metachunk_on=False,
        metadoc_on=False,
        intake_configs={
            "convert": {"base_url": "http://gotenberg:3000"},
            # Seed the page-count admission ceiling explicitly so a new collection carries it in its
            # blob (existing blobs that lack it fall back to the node's own 2000 default at build).
            "pdf_probe": {"max_pages": 2000},
        },
        classify_config=dict(_VLM_ENDPOINT),
        chains={
            "scanned_text_ocr": ChainSpec(
                family="ocr",
                steps=[
                    ChainStep(kind="rapidocr", config={}, score_below=0.4),
                    ChainStep(kind="mistral", config={"api_key": "SET_ME"}),
                ],
            ),
            "photo_vlm": ChainSpec(
                family="vlm",
                steps=[
                    ChainStep(
                        kind="openai_compatible",
                        config={
                            **_VLM_ENDPOINT,
                            "system_prompt": "Caption this photo for retrieval.",
                        },
                    )
                ],
            ),
            "chart_vlm": ChainSpec(
                family="vlm",
                steps=[
                    ChainStep(
                        kind="openai_compatible",
                        config={
                            **_VLM_ENDPOINT,
                            "system_prompt": "Read this chart and transcribe its data for retrieval.",
                            "extract_table": True,
                        },
                    )
                ],
            ),
            "diagram_vlm": ChainSpec(
                family="vlm",
                steps=[
                    ChainStep(
                        kind="openai_compatible",
                        config={
                            **_VLM_ENDPOINT,
                            "system_prompt": "Rewrite this diagram as searchable text.",
                        },
                    )
                ],
            ),
        },
        stack=[
            StackMethod(kind="doc_meta", config={}),
            StackMethod(kind="breadcrumb", config={}),
        ],
        metachunk_config=dict(METAGEN_PREP_NO_ENDPOINT),
        metachunk_chain=_metagen_chain(_LLM_ENDPOINT),
        metadoc_config=dict(METAGEN_PREP_NO_ENDPOINT),
        metadoc_chain=_metagen_chain(_LLM_ENDPOINT),
        # Explicit dense + sparse slots on the SAME in-stack bge_server → one combined call/batch.
        embed_chain=ChainSpec(
            family="embed",
            steps=[
                ChainStep(
                    kind="dense_sparse",
                    config={
                        "dense": dict(_BGE_SLOT),
                        "sparse": dict(_BGE_SLOT),
                    },
                )
            ],
        ),
    )


def light_state() -> PipelineState:
    """
    Build the LIGHT pipeline state — a fast, local, free retrieval core.

    Takes the stock state and switches every ENRICHMENT stage off: the per-figure figure enrich,
    the whole contextualize stack, and both metadata-generation scopes (chunk + document). What
    remains is intake → parse → chunk → embed → deliver (render stays on — it is local), so a
    collection on this preset ingests any document with no figure VLM, no contextualisation and no
    metagen — the cheapest path to searchable vectors.

    Returns:
        PipelineState: The light canonical state (assembled into light_blob()).
    """
    state = default_state()
    state.enrich_on = False
    state.stack = []
    state.metachunk_on = False
    state.metadoc_on = False
    return state


def ocr_scan_state() -> PipelineState:
    """
    Build the OCR-SCAN pipeline state — a local OCR pass over scanned / image-only documents.

    Takes the stock state and turns the per-figure ENRICH stage ON in ``uniform`` mode with the
    ``ocr`` treatment, wired to a LOCAL RapidOCR chain (no provider-hosted escalation): every figure
    — including the full-page images a scanned PDF parses into — is read as text so its content
    becomes searchable. Deliberately uses ONLY the local ``rapidocr`` step (the stock default's
    ``mistral`` OCR escalation is dropped) so the preset stays preflight-clean and free: it ingests a
    scanned corpus with ZERO external configuration, exactly like the stock default does for a born-
    digital one. The contextualize stack and metagen stay as the stock default (local stack on,
    provider-hosted metagen off).

    Returns:
        PipelineState: The OCR-scan canonical state (assembled into ocr_scan_blob()).
    """
    state = default_state()
    state.enrich_on = True
    state.figure_enrich_mode = "uniform"
    state.uniform_treatment = "ocr"
    state.chains = {
        "scanned_text_ocr": ChainSpec(family="ocr", steps=[ChainStep(kind="rapidocr", config={})])
    }
    return state


def high_precision_state() -> PipelineState:
    """
    Build the HIGH-PRECISION pipeline state — finer chunks for sharper hybrid retrieval.

    Takes the stock state and tightens the structure-aware chunker to SMALLER units (target 256 /
    hard cap 512 tokens, overlap 96) so each embedded chunk is more focused — the single highest-
    leverage knob for retrieval precision — while the local contextualize stack (doc_meta +
    breadcrumb) and the dense+sparse embed (bge_server) the default already ships keep it hybrid-
    ready out of the box. Everything provider-hosted (figure VLM enrich, chunk/document metagen)
    stays OFF, so this preset is still preflight-clean and free; a user opts those in in the studio.

    Returns:
        PipelineState: The high-precision canonical state (assembled into high_precision_blob()).
    """
    state = default_state()
    state.chunker_config = {"target_tokens": 256, "max_tokens": 512, "overlap_tokens": 96}
    return state


# Albert API (the French State's OpenAI-compatible endpoint): its model ALIASES, not the model ids
# behind them, so a collection follows the alias when Albert moves it to a newer model. Calls are
# quota-aware (rate-limit headers, wait or suspend on a refusal); the per-minute token limit is the
# smallest published one for the chat aliases (Experimentation tier), raised per collection on a
# larger tier. The key stays empty: the studio flags it until the user sets it.
ALBERT_BASE_URL = "https://albert.api.etalab.gouv.fr/v1"
_ALBERT_QUOTA = {"mode": "headers", "minute_token_limit": 128_000}
_ALBERT_CHAT = {"base_url": ALBERT_BASE_URL, "api_key": "", "model": "openweight-medium"}
_ALBERT_LIGHT_VISION = {**_ALBERT_CHAT, "model": "openweight-small"}


def albert_state() -> PipelineState:
    """
    Build the ALBERT pipeline state — the stock pipeline with every hosted call on Albert API.

    Takes the stock state, turns figure enrichment and chunk/document metadata generation ON and
    points each provider-hosted node at Albert's aliases: the figure descriptions (photo, chart,
    diagram) and the metadata on ``openweight-medium``, the one-word figure classification on the
    lighter ``openweight-small``. Every such call is quota-aware (``quota.mode=headers``). The
    scanned-text OCR keeps only the local RapidOCR step (the stock Mistral escalation would need a
    second provider's key). Parsing, contextualization and embedding stay local (bge_server).

    Unlike the other presets, hosted stages are ON: a stage turned off is not stored in the blob, so
    an off stage could not keep Albert's endpoint. The metadata endpoint sits on each structgen chain
    head, the step the studio edits (the prep node has no form). The key is left empty for the user
    to set: the studio flags it, and preflight stops a run before any spend until it is set. Metadata
    generation calls nothing until the collection's contract declares a generated field.

    Returns:
        PipelineState: The Albert canonical state (assembled into albert_blob()).
    """
    state = default_state()
    state.enrich_on = state.metachunk_on = state.metadoc_on = True
    state.classify_config = {**_ALBERT_LIGHT_VISION, "quota": dict(_ALBERT_QUOTA)}
    state.chains["scanned_text_ocr"] = ChainSpec(
        family="ocr", steps=[ChainStep(kind="rapidocr", config={})]
    )
    for slot in ("photo_vlm", "chart_vlm", "diagram_vlm"):
        step = state.chains[slot].steps[0]
        step.config = {**step.config, **_ALBERT_CHAT, "quota": dict(_ALBERT_QUOTA)}
    # The metadata endpoint and its key sit on each chain head (the studio's editable step).
    state.metachunk_chain = _metagen_chain({**_ALBERT_CHAT, "quota": dict(_ALBERT_QUOTA)})
    state.metadoc_chain = _metagen_chain({**_ALBERT_CHAT, "quota": dict(_ALBERT_QUOTA)})
    return state


__all__ = [
    "ChainSpec",
    "PipelineState",
    "default_state",
    "light_state",
    "ocr_scan_state",
    "high_precision_state",
    "albert_state",
    "ALBERT_BASE_URL",
    "METAGEN_PREP_NO_ENDPOINT",
]
