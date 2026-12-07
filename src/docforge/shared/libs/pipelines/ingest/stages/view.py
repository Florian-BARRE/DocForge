# ====== Code Summary ======
# StageViewer — turns a PipelineState into the StageCatalog the UI renders: the FULL ordered
# skeleton, every canonical stage present (disabled ones with enabled=False so the rail shows the
# whole chain, greyed where off). Per stage it fills the interaction face from the spec, the current
# provider/config from the state, the enrich model chains (one ChainView per figure-class site, each
# flagged with its family so the UI colours them apart) and the contextualize method stack. The
# available kinds come from the live registry, so a new provider folder shows up with zero edits. A
# metadata stage's config lives on its prep node, which the palette does not offer (internal wiring):
# its schema rides on the stage so the studio can edit the stage's default endpoint and key.

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.registry import NodeRegistry

# ====== Local Project Imports ======
from .embed_slots import EmbedSlots
from .models import ChainView, StageCatalog, StageView
from .spec import StageKey, StageSpecs
from .state import ChainSpec, PipelineState

# The stages that call an external hosted model (VLM/LLM) with no reachable in-stack default — they
# ship OFF, so a fresh collection ingests without them. Used to word their "opt-in" caveat.
_PROVIDER_HOSTED_STAGES = frozenset(
    {StageKey.ENRICH, StageKey.METAGEN_CHUNK, StageKey.METAGEN_DOCUMENT}
)

# The stages whose config sits on a node the palette does not offer: (family, kind) of that node.
_INTERNAL_CONFIG_NODES = {
    StageKey.METAGEN_CHUNK: ("metagen", "chunk_prep"),
    StageKey.METAGEN_DOCUMENT: ("metagen", "document_prep"),
}


class StageViewer:
    """Static viewer building the product-level StageCatalog from a PipelineState."""

    logger = loggerplusplus.bind(identifier="StageViewer")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("StageViewer is a static-only class and cannot be instantiated.")

    @classmethod
    def catalog(cls, state: PipelineState) -> StageCatalog:
        """
        Build the full stage catalog for a pipeline state.

        Args:
            state (PipelineState): The canonical state to view.

        Returns:
            StageCatalog: The ordered skeleton, disabled stages included.
        """
        return StageCatalog(stages=[cls.__stage(meta, state) for meta in StageSpecs.ORDER])

    @classmethod
    def __stage(cls, meta, state: PipelineState) -> StageView:
        """Build one stage's view from its spec and the current state."""
        enabled = cls.__enabled(meta.key, state)
        provider, available = cls.__provider(meta, state)
        return StageView(
            key=meta.key,
            title=meta.title,
            description=meta.description,
            kind=meta.kind,
            enabled=enabled,
            removable=meta.removable,
            family=meta.family,
            provider=provider,
            available=available,
            config=cls.__config(meta.key, state),
            chains=cls.__chains(meta.key, state),
            stack=list(state.stack) if meta.key == StageKey.CONTEXTUALIZE else [],
            slots=EmbedSlots.views(state) if meta.key == StageKey.EMBED else [],
            requires=list(meta.requires),
            notes=cls.__notes(meta, state, enabled),
            config_schema=cls.__config_schema(meta.key),
        )

    @staticmethod
    def __config_schema(key: str) -> dict | None:
        """The schema of a stage config held by a node the palette does not describe, else None."""
        node = _INTERNAL_CONFIG_NODES.get(key)
        if node is None:
            return None
        return NodeRegistry.get(*node).describe().config_schema

    @classmethod
    def __enabled(cls, key: str, state: PipelineState) -> bool:
        """Whether a stage is currently part of the pipeline."""
        return {
            StageKey.LANGUAGE: state.language_on,
            StageKey.RENDER: state.render_on,
            StageKey.ENRICH: state.enrich_on,
            StageKey.CONTEXTUALIZE: bool(state.stack),
            StageKey.METAGEN_CHUNK: state.metachunk_on,
            StageKey.METAGEN_DOCUMENT: state.metadoc_on,
            StageKey.EMBED: state.embed_on,
        }.get(key, True)

    # Chain-capable provider stages → the state ChainSpec they carry (head = selected provider).
    __CHAIN_STAGES = {StageKey.PARSE: "parse_chain", StageKey.EMBED: "embed_chain"}

    # Metagen stages → the state field of their structgen ladder (a TOGGLE that ALSO carries a
    # chain, like enrich: its config is the prep endpoint, its chain is the model ladder).
    __METAGEN_CHAINS = {
        StageKey.METAGEN_CHUNK: "metachunk_chain",
        StageKey.METAGEN_DOCUMENT: "metadoc_chain",
    }

    @classmethod
    def __provider(cls, meta, state: PipelineState) -> tuple[str | None, list[str]]:
        """The selected kind + the family's available kinds (provider stages only)."""
        if meta.kind != "provider":
            return None, []
        if meta.key in cls.__CHAIN_STAGES:
            head = (
                cls.__chain(state, meta.key).steps[0]
                if cls.__chain(state, meta.key).steps
                else None
            )
            selected: str | None = head.kind if head else None
        else:
            selected = {StageKey.CHUNK: state.chunker_kind}.get(meta.key)
        return selected, cls.__selectable(meta.family) if meta.family else []

    @staticmethod
    def __selectable(family: str) -> list[str]:
        """The family's SELECTABLE kinds (internal / legacy kinds are never offered)."""
        return sorted(card.kind for card in NodeRegistry.catalog(family))

    @classmethod
    def __config(cls, key: str, state: PipelineState) -> dict | None:
        """The single editable config a stage exposes (None for composite/stack stages)."""
        if key in cls.__CHAIN_STAGES:
            steps = cls.__chain(state, key).steps
            return dict(steps[0].config) if steps else {}
        return {
            # Surface the enrich topology selectors on the stage config so the schema-driven form
            # exposes them; the state values win so they show the current mode/treatment even in
            # uniform mode, where there is no classify node and classify_config reads back empty.
            StageKey.ENRICH: {
                **state.classify_config,
                "figure_enrich_mode": state.figure_enrich_mode,
                "uniform_treatment": state.uniform_treatment,
            },
            # Convert is a fixed converter node whose config lives in the intake node map (keyed by
            # node id), surfaced here so its base_url + optional basic-auth render in the stage rail.
            StageKey.CONVERT: dict(state.intake_configs.get("convert", {})),
            StageKey.LANGUAGE: state.language_config,
            StageKey.RENDER: state.render_config,
            StageKey.CHUNK: state.chunker_config,
            StageKey.METAGEN_CHUNK: state.metachunk_config,
            StageKey.METAGEN_DOCUMENT: state.metadoc_config,
        }.get(key)

    @classmethod
    def __chains(cls, key: str, state: PipelineState) -> list[ChainView]:
        """The model chains a stage exposes — a provider stage's own chain, or the enrich sites."""
        # Parse and embed are chain-capable provider stages: each carries its own single ordered
        # chain (a 1-entry list for the stock 1-step default, the full chain when longer).
        if key in cls.__CHAIN_STAGES:
            return [cls.__stage_chain_view(key, state)]
        # Metagen stages carry a structgen ladder alongside their prep config.
        if key in cls.__METAGEN_CHAINS:
            return [cls.__metagen_chain_view(key, state)]
        # Contextualize is a stack, but each llm method carries its own generic-llm chain: surface one
        # ChainView per llm method so the UI shows its available kinds + current steps (edited via
        # SetStack, so these views are informational — the chain lives on the StackMethod).
        if key == StageKey.CONTEXTUALIZE:
            return cls.__stack_chain_views(state)
        if key != StageKey.ENRICH:
            return []
        views: list[ChainView] = []
        for branch in StageSpecs.FIGURE_BRANCHES:
            spec = state.chains.get(branch.slot)
            views.append(
                ChainView(
                    slot=branch.slot,
                    title=branch.title,
                    description=branch.description,
                    family=branch.family,
                    available=NodeRegistry.kinds(branch.family),
                    steps=list(spec.steps) if spec else [],
                )
            )
        return views

    @classmethod
    def __chain(cls, state: PipelineState, key: str) -> ChainSpec:
        """The ChainSpec a chain-capable stage holds in the state."""
        return getattr(state, cls.__CHAIN_STAGES[key])

    @classmethod
    def __stage_chain_view(cls, key: str, state: PipelineState) -> ChainView:
        """A chain-capable provider stage's own chain, as a single ChainView keyed by the stage."""
        meta = StageSpecs.meta(key)
        chain = cls.__chain(state, key)
        family = meta.family or chain.family
        return ChainView(
            slot=meta.key,
            title=meta.title,
            description=meta.description,
            family=family,
            available=cls.__selectable(family),
            steps=list(chain.steps),
        )

    @classmethod
    def __stack_chain_views(cls, state: PipelineState) -> list[ChainView]:
        """One ChainView per llm stack method — its generic-llm chain + the family's available kinds."""
        views: list[ChainView] = []
        for index, method in enumerate(state.stack):
            if method.kind != "llm":
                continue
            chain = method.chain
            views.append(
                ChainView(
                    slot=f"contextualize.{index}",
                    title="LLM context chain",
                    description="The fallback chain the situating model call escalates through.",
                    family="llm",
                    available=NodeRegistry.kinds("llm"),
                    steps=list(chain.steps) if chain else [],
                )
            )
        return views

    @classmethod
    def __metagen_chain_view(cls, key: str, state: PipelineState) -> ChainView:
        """A metagen stage's structgen ladder, as a single ChainView keyed by the stage."""
        meta = StageSpecs.meta(key)
        chain: ChainSpec = getattr(state, cls.__METAGEN_CHAINS[key])
        return ChainView(
            slot=meta.key,
            title=meta.title,
            description=meta.description,
            family="structgen",
            available=NodeRegistry.kinds("structgen"),
            steps=list(chain.steps),
        )

    @classmethod
    def __notes(cls, meta, state: PipelineState, enabled: bool) -> str | None:
        """A short caveat surfaced to the user for the stages that warrant one."""
        if meta.key == StageKey.ENRICH and enabled and not state.render_on:
            return "Enrichment needs the render stage to embed figure crops — enable it."
        if meta.key in _INTERNAL_CONFIG_NODES and enabled:
            return cls.__missing_key_note(cls.__config(meta.key, state) or {})
        # A disabled removable stage is off the pipeline; re-enabling starts from defaults.
        if meta.removable and not enabled:
            # Provider-hosted stages ship OFF by design: they call an external LLM/VLM that has no
            # reachable default. Say so, so the greyed card reads as an intentional opt-in.
            if meta.key in _PROVIDER_HOSTED_STAGES:
                return (
                    "Provider-hosted — ships off. Enable it and point it at a reachable "
                    "endpoint; a fresh collection ingests without it."
                )
            note = "Disabled — re-enabling restores this stage's default configuration."
            if meta.key == StageKey.EMBED:
                return f"{note} No vectors are indexed while off."
            return note
        return None

    @staticmethod
    def __missing_key_note(config: dict) -> str | None:
        """The caveat of a metadata stage whose hosted (https) default endpoint has no API key."""
        base_url, api_key = config.get("base_url"), config.get("api_key")
        hosted = isinstance(base_url, str) and base_url.strip().lower().startswith("https://")
        if hosted and not (isinstance(api_key, str) and api_key.strip()):
            return (
                "This stage's API key is empty: type it in the API key field next to the stage's "
                "endpoint before ingesting, or preflight stops the run."
            )
        return None


__all__ = ["StageViewer"]
