# ====== Code Summary ======
# The stage LAYER's data contracts — the simple product-level view over the graph pipeline and the
# actions that mutate it. StageCatalog is the whole ordered skeleton (disabled stages present with
# enabled=False, so the UI shows the full rail greyed where off). A StageView describes one stage:
# its interaction face (StageKind), its current provider/config, the model-call chains (enrich) and
# the ordered method stack (contextualize). StageAction is the discriminated union of everything the
# user can do: toggle a stage, pick a provider, edit a config, build a fallback chain, order a
# stack. Every field is described — the backend-driven UI carries zero hardcoded pipeline text.

# ====== Standard Library Imports ======
from typing import Annotated, Any, Literal

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, ConfigDict, Field

# ====== Local Project Imports ======
from .spec import StageKind


class ChainStep(BaseModel):
    """
    One provider in a fallback chain — a single model-call attempt.

    Every step falls through to the NEXT step on failure; ``score_below`` adds a quality
    escalation (take the next step when this one's score is under the threshold). The last step
    has the final say.

    Attributes:
        kind (str): Registry kind within the chain's family (e.g. ``rapidocr``, ``mistral``).
        config (dict): The provider's config (endpoint, key, prompt…).
        score_below (float | None): Escalate to the next step when this step's score is below
            this threshold; null means fall through on failure only (or the step is terminal).
    """

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(description="Registry kind within the chain's family.")
    config: dict[str, Any] = Field(
        default_factory=dict, description="The provider's config (endpoint, key, prompt…)."
    )
    score_below: float | None = Field(
        default=None,
        description="Escalate to the next step when the score is below this; null = on failure only.",
    )


class ChainSpec(BaseModel):
    """A fallback chain's canonical state — its family and its ordered steps.

    Defined here (beside ChainStep) so a StackMethod can carry its own chain without the models
    module importing the state module (which would be a cycle). The state module re-exports it.

    Attributes:
        family (str): The model family the chain draws from (ocr / vlm / llm).
        steps (list[ChainStep]): The ordered providers of the chain (cheap → robust).
    """

    model_config = ConfigDict(extra="forbid")

    family: str = Field(description="The model family the chain draws from (ocr / vlm / llm).")
    steps: list[ChainStep] = Field(
        default_factory=list, description="The ordered providers of the chain."
    )


class ChainView(BaseModel):
    """
    A fallback chain the user can build at one model-call site of a stage.

    Flagged with its family so the UI can colour chains distinctly from the linear stage rail.

    Attributes:
        slot (str): Stable slot key of the model-call site (e.g. ``scanned_text_ocr``).
        title (str): Human label of the site.
        description (str): What this model call is for.
        family (str): The model family the chain draws from (``ocr`` / ``vlm`` / ``llm``).
        available (list[str]): The registry kinds available in the family (the step choices).
        steps (list[ChainStep]): The ordered providers of the chain (cheap → robust).
    """

    slot: str = Field(description="Stable slot key of the model-call site.")
    title: str = Field(description="Human label of the model-call site.")
    description: str = Field(description="What this model call is for.")
    family: str = Field(description="The model family the chain draws from (ocr / vlm / llm).")
    available: list[str] = Field(
        default_factory=list, description="Registry kinds available in the family (step choices)."
    )
    steps: list[ChainStep] = Field(
        default_factory=list, description="The ordered providers of the chain (cheap → robust)."
    )


class ProviderSlotView(BaseModel):
    """
    One provider SLOT of a stage node — e.g. the embed node's dense and sparse providers.

    A slot is chosen independently of its siblings (SetProvider with ``slot``), configured on its own
    (SetStageConfig with ``slot``) and may be OFF (``provider`` null) — e.g. a sparse-only embedder.

    Attributes:
        slot (str): Stable slot key (``dense`` / ``sparse``).
        title (str): Human label of the slot.
        description (str): What the slot's provider produces.
        provider (str | None): The selected provider kind, or null when the slot is off.
        available (list[str]): The provider kinds that can fill this slot.
        config (dict | None): The slot's current provider config (``kind`` included), null when off.
        config_schemas (dict[str, dict]): The JSON schema of each available kind's slot config.
    """

    slot: str = Field(description="Stable slot key (dense / sparse).")
    title: str = Field(description="Human label of the slot.")
    description: str = Field(description="What the slot's provider produces.")
    provider: str | None = Field(
        default=None, description="The selected provider kind; null when the slot is off."
    )
    available: list[str] = Field(
        default_factory=list, description="The provider kinds that can fill this slot."
    )
    config: dict[str, Any] | None = Field(
        default=None, description="The slot's current provider config (null when off)."
    )
    config_schemas: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="JSON schema of each available kind's slot config."
    )


class StackMethod(BaseModel):
    """
    One method of a stackable stage — a node in the ordered composition.

    A simple method (doc_meta, breadcrumb, sliding) compiles to a single node and carries no chain.
    The ``llm`` method compiles to a ``prep → ForEach(llm chain [+ keep_raw]) → apply`` topology, so
    it additionally carries the generic-``llm`` fallback ``chain`` its ForEach body runs — edited in
    place through SetStack (the chain is part of the method, not a separate position-addressed edit).

    Attributes:
        kind (str): Registry kind within the stack's family (e.g. ``doc_meta``, ``breadcrumb``).
        config (dict): The method's config (for ``llm``, the prep's view/scope + stage knobs).
        chain (ChainSpec | None): The method's model chain — ``None`` for a simple method, the
            generic-``llm`` chain the ForEach body runs for the ``llm`` method.
    """

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(description="Registry kind within the stack's family.")
    config: dict[str, Any] = Field(default_factory=dict, description="The method's config.")
    chain: ChainSpec | None = Field(
        default=None,
        description="The method's model chain (llm method only; null for a simple method).",
    )


class StageView(BaseModel):
    """
    The product-level view of one pipeline stage — everything the UI renders for it.

    Attributes:
        key (str): Stable stage key.
        title (str): Human label.
        description (str): What the stage does.
        kind (StageKind): Interaction face (fixed / toggle / provider / stack).
        enabled (bool): Whether the stage is currently part of the pipeline.
        removable (bool): Whether the stage can be toggled off (fixed stages are False).
        family (str | None): The registry family the stage draws its node(s) from.
        provider (str | None): The currently selected kind (provider stages).
        available (list[str]): The kinds offered by the family (provider stages).
        config (dict | None): The current node config (single-config stages; None otherwise).
        chains (list[ChainView]): The stage's fallback chains — parse/embed (one), metagen (one per
            scope), the enrich per-figure-site chains, and one per contextualize llm method; empty
            for a stage with no model-call site.
        stack (list[StackMethod]): The ordered methods (contextualize; empty elsewhere).
        slots (list[ProviderSlotView]): The independent provider slots of the stage node (embed:
            dense + sparse); empty for a stage without slots.
        requires (list[str]): Keys of the stages this one depends on.
        notes (str | None): A caveat shown to the user (e.g. a required config to fill).
        config_schema (dict | None): The JSON schema of ``config`` when no palette card describes
            the node holding it (the metagen prep, an internal node); None when the palette does.
    """

    key: str = Field(description="Stable stage key.")
    title: str = Field(description="Human label of the stage.")
    description: str = Field(description="What the stage does.")
    kind: StageKind = Field(description="Interaction face (fixed / toggle / provider / stack).")
    enabled: bool = Field(description="Whether the stage is currently part of the pipeline.")
    removable: bool = Field(description="Whether the stage can be toggled off.")
    family: str | None = Field(
        default=None, description="The registry family the stage draws its node(s) from."
    )
    provider: str | None = Field(
        default=None, description="The currently selected kind (provider stages)."
    )
    available: list[str] = Field(
        default_factory=list, description="The kinds offered by the family (provider stages)."
    )
    config: dict[str, Any] | None = Field(
        default=None, description="The current node config (single-config stages)."
    )
    chains: list[ChainView] = Field(
        default_factory=list, description="The per-site model chains (enrich; empty elsewhere)."
    )
    stack: list[StackMethod] = Field(
        default_factory=list, description="The ordered methods (contextualize; empty elsewhere)."
    )
    slots: list[ProviderSlotView] = Field(
        default_factory=list,
        description="The independent provider slots of the stage node (embed: dense + sparse).",
    )
    requires: list[str] = Field(
        default_factory=list, description="Keys of the stages this one depends on."
    )
    notes: str | None = Field(default=None, description="A caveat shown to the user.")
    config_schema: dict[str, Any] | None = Field(
        default=None,
        description="The JSON schema of `config` when no palette card describes its node (the "
        "metadata stages' prep node); null when the palette does.",
    )


class StageCatalog(BaseModel):
    """
    The full ordered skeleton — every canonical stage, disabled ones present with enabled=False.

    Attributes:
        stages (list[StageView]): The stages in run order (the vertical rail the UI renders).
    """

    stages: list[StageView] = Field(
        default_factory=list, description="The stages in run order (the vertical rail)."
    )


class EnableStage(BaseModel):
    """Turn a removable stage on (enabling its dependencies too)."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["enable_stage"] = "enable_stage"
    stage: str = Field(description="Key of the stage to enable.")


class DisableStage(BaseModel):
    """Turn a removable stage off (cascading to the stages that depend on it)."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["disable_stage"] = "disable_stage"
    stage: str = Field(description="Key of the stage to disable.")


class SetProvider(BaseModel):
    """Pick the provider of an exclusive stage — swap the kind, reset its config to defaults.

    On a chain stage (parse / embed) re-picking the SAME kind keeps its stored secret (an omitted
    secret is inherited from the same provider; a different kind never inherits one). With a
    ``slot`` (embed: ``dense`` / ``sparse``) it picks that slot's provider instead — ``kind`` null
    turns the slot OFF (at least one embed slot must stay on).
    """

    model_config = ConfigDict(extra="forbid")

    action: Literal["set_provider"] = "set_provider"
    stage: str = Field(description="Key of the provider stage.")
    slot: str | None = Field(
        default=None,
        description="Provider slot of the stage node (embed: dense / sparse); null = the stage's "
        "own provider.",
    )
    kind: str | None = Field(
        description="The kind to select — a registry kind of the stage's family, or (with a slot) a "
        "slot provider kind; null with a slot turns that slot off."
    )


class SetStageConfig(BaseModel):
    """Edit a stage node's config — a whole-dict replacement (default) or a key-level merge."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["set_config"] = "set_config"
    stage: str = Field(description="Key of the stage whose config is edited.")
    node: str | None = Field(
        default=None,
        description="Id of the target node inside a multi-node stage; null = the stage's primary "
        "node (e.g. metagen's chunk/document node, intake's convert node).",
    )
    slot: str | None = Field(
        default=None,
        description="Provider slot whose config is edited (embed: dense / sparse) — the slot's "
        "provider kind is kept; null = the node config itself.",
    )
    config: dict[str, Any] = Field(
        description="The config dict — the full new config (replace) or the keys to change (merge; "
        "a null value deletes that key so it falls back to its default)."
    )
    mode: Literal["replace", "merge"] = Field(
        default="replace",
        description="replace = the config IS the node's new config (omitted keys are dropped); "
        "merge = {**current, **config}, a null value deleting the key (safe single-key edits that "
        "keep every other key, secrets included).",
    )


class SetChain(BaseModel):
    """Rebuild a fallback chain — an enrich per-figure site, or a chain-capable stage itself.

    A step that omits its secret (api_key / password) keeps the one of the same provider in the
    current chain (same kind at that position, or same kind + endpoint after a reorder); an explicit
    ``""`` clears it.
    """

    model_config = ConfigDict(extra="forbid")

    action: Literal["set_chain"] = "set_chain"
    stage: str = Field(
        description="Key of the stage owning the chain (enrich, or a provider stage)."
    )
    slot: str | None = Field(
        default=None,
        description="Slot key of an enrich model-call site (e.g. scanned_text_ocr); null = the "
        "stage itself is the chain site (e.g. parse).",
    )
    steps: list[ChainStep] = Field(
        description="The ordered providers of the chain (cheap → robust; last has the final say)."
    )


class SetStack(BaseModel):
    """Rebuild the ordered method stack of a stackable stage (contextualize)."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["set_stack"] = "set_stack"
    stage: str = Field(description="Key of the stackable stage (contextualize).")
    steps: list[StackMethod] = Field(
        description="The methods in application order (empty disables the stage)."
    )


# Discriminated union — the server selects the action from its ``action`` tag on load.
type StageAction = Annotated[
    EnableStage | DisableStage | SetProvider | SetStageConfig | SetChain | SetStack,
    Field(discriminator="action"),
]


__all__ = [
    "ChainStep",
    "ChainSpec",
    "ChainView",
    "ProviderSlotView",
    "StackMethod",
    "StageView",
    "StageCatalog",
    "EnableStage",
    "DisableStage",
    "SetProvider",
    "SetStageConfig",
    "SetChain",
    "SetStack",
    "StageAction",
]
