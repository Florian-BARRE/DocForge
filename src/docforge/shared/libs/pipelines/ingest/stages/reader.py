# ====== Code Summary ======
# StateReader — parses an ingestion blob back into a PipelineState (the inverse of the assembler).
# It derives the stage-level truth FROM the graph by family first (so renamed node ids still read):
# which optional stages are present, the selected provider kinds and their configs, the ordered
# contextualize stack, and — the subtle part — the loops. There are now THREE ForEach loops (enrich +
# the two metagen scopes), so the enrich loop is told apart by its BODY (only it carries a
# figure_classify), and each metagen ladder is read via MetagenReader (its prep + structgen chain).
# The generic chain walk is delegated to ChainWalker. What the reader captures, the assembler re-emits
# verbatim, so a view→apply→view round-trip is stable.

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import WhenEquals
from shared_libs.pipelines.build.blob import (
    ActionNodeBlob,
    ForEachNodeBlob,
    GroupNodeBlob,
    NodeBlob,
)
from shared_libs.pipelines.edit.topology import BlobTopology
from shared_libs.pipelines.nodes.embed.dense_sparse import DENSE_SPARSE_KIND, EmbedLegacyMigration

# ====== Local Project Imports ======
from .chain_walk import ChainWalker
from .contextualize_read import ContextualizeReader
from .metagen_read import MetagenReader
from .models import ChainStep, StackMethod
from .spec import StageSpecs
from .state import ChainSpec, PipelineState

_MODEL_FAMILIES = {"ocr", "vlm", "llm"}


class StateReader:
    """Static reader that derives a PipelineState from an ingestion blob."""

    logger = loggerplusplus.bind(identifier="StateReader")

    # The two enrich slots whose key DIFFERS between the two topology modes for a VLM treatment:
    # uniform reads its single describe chain from figure_describe_vlm, classified reads its visual
    # branches from photo_vlm / chart_vlm / diagram_vlm. An OCR treatment shares one slot
    # (scanned_text_ocr) across both modes, so only the VLM slots need bridging on read.
    _UNIFORM_VLM_SLOT = "figure_describe_vlm"
    _UNIFORM_OCR_SLOT = "scanned_text_ocr"

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("StateReader is a static-only class and cannot be instantiated.")

    @classmethod
    def read(cls, blob: GroupNodeBlob) -> PipelineState:
        """
        Derive the canonical PipelineState from a blob.

        Args:
            blob (GroupNodeBlob): The ingestion blob to read.

        Returns:
            PipelineState: The stage-level state the view and compiler operate on.
        """
        ordered = BlobTopology.ordered_nodes(blob)
        actions = {node.id: node for node in ordered if isinstance(node, ActionNodeBlob)}
        enrich_loop = cls.__enrich_loop(ordered)
        chunk_prep = MetagenReader.prep(ordered, "chunk_prep")
        doc_prep = MetagenReader.prep(ordered, "document_prep")

        chunker = cls.__by_family(ordered, "chunker")
        metachunk_config, metachunk_chain = MetagenReader.lift_endpoint(
            cls.__config_of(chunk_prep), MetagenReader.chain(ordered, chunk_prep)
        )
        metadoc_config, metadoc_chain = MetagenReader.lift_endpoint(
            cls.__config_of(doc_prep), MetagenReader.chain(ordered, doc_prep)
        )

        state = PipelineState(
            intake_configs=cls.__intake_configs(actions),
            parse_chain=cls.__linear_chain(blob, ordered, "parser", "docling"),
            language_on=cls.__by_family(ordered, "docmeta") is not None,
            language_config=cls.__config_of(cls.__by_family(ordered, "docmeta")),
            render_on=cls.__by_family(ordered, "render") is not None,
            render_config=cls.__config_of(cls.__by_family(ordered, "render")),
            enrich_on=enrich_loop is not None,
            chunker_kind=chunker.kind if chunker else "structure_aware",
            chunker_config=dict(chunker.config) if chunker else {},
            stack=cls.__stack(ordered),
            metachunk_on=chunk_prep is not None,
            metachunk_config=metachunk_config,
            metachunk_chain=metachunk_chain,
            metadoc_on=doc_prep is not None,
            metadoc_config=metadoc_config,
            metadoc_chain=metadoc_chain,
            embed_on=cls.__by_family(ordered, "embed") is not None,
            embed_chain=cls.__embed_chain(blob, ordered),
        )
        # Enrich internals — the mode, the classifier config, the chains and the loop concurrency
        # (read straight off the ForEach, so a blob omitting it round-trips to the stock 4). The mode
        # is DERIVED from topology: a body with a classifier is classified, one without is ocr_only.
        if enrich_loop is not None:
            classify = cls.__body_classify(enrich_loop.body)
            if classify is not None:
                state.figure_enrich_mode = "classified"
                state.classify_config = dict(classify.config)
                state.chains = cls.__derive_chains(enrich_loop.body)
            else:
                treatment, chains = cls.__derive_uniform(enrich_loop.body)
                state.figure_enrich_mode = "uniform"
                state.uniform_treatment = treatment
                state.chains = chains
            state.figure_concurrency = enrich_loop.max_concurrency
        return state

    @classmethod
    def __by_family(cls, ordered: list[NodeBlob], family: str) -> ActionNodeBlob | None:
        """The first root action node of a family (families are single-node at root)."""
        return next(
            (n for n in ordered if isinstance(n, ActionNodeBlob) and n.family == family), None
        )

    @classmethod
    def __enrich_loop(cls, ordered: list[NodeBlob]) -> ForEachNodeBlob | None:
        """The enrich per-figure loop — the only ForEach whose body carries ``enrich``-family nodes.

        Three+ ForEach loops share the root (enrich + the two metagen scopes + any contextualize llm
        loop). Detecting by the ``enrich`` family (figure_entry is always present, in both classified
        AND ocr_only bodies) is what tells the enrich loop apart even when there is no classifier —
        metagen/contextualize bodies never carry an enrich-family node.
        """
        return next(
            (n for n in ordered if isinstance(n, ForEachNodeBlob) and cls.__is_enrich_body(n.body)),
            None,
        )

    @staticmethod
    def __is_enrich_body(body: GroupNodeBlob) -> bool:
        """Whether a ForEach body is the enrich loop's (carries at least one enrich-family node)."""
        return any(isinstance(n, ActionNodeBlob) and n.family == "enrich" for n in body.nodes)

    @staticmethod
    def __config_of(node: ActionNodeBlob | None) -> dict:
        """The config of a node, or an empty dict when absent."""
        return dict(node.config) if node is not None else {}

    @classmethod
    def __intake_configs(cls, actions: dict[str, ActionNodeBlob]) -> dict[str, dict]:
        """Capture the fixed intake nodes' configs (only the ones actually carrying config)."""
        captured: dict[str, dict] = {}
        for node_id in ("probe", "admit", "convert", "pdf_probe", "address"):
            node = actions.get(node_id)
            if node is not None and node.config:
                captured[node_id] = dict(node.config)
        return captured

    @classmethod
    def __stack(cls, ordered: list[NodeBlob]) -> list[StackMethod]:
        """The ordered contextualize methods (root order = application order).

        Delegated to ContextualizeReader: a simple method is one node, while the llm method is the
        externalised prep → ForEach(llm chain [+ keep_raw]) → apply topology whose chain is walked
        out of the loop body and whose apply is skipped.
        """
        return ContextualizeReader.stack(ordered)

    @classmethod
    def __body_classify(cls, body: GroupNodeBlob) -> ActionNodeBlob | None:
        """The classifier node of the enrich body (the switch driver)."""
        return next(
            (
                n
                for n in body.nodes
                if isinstance(n, ActionNodeBlob) and n.kind == "figure_classify"
            ),
            None,
        )

    @classmethod
    def __derive_chains(cls, body: GroupNodeBlob) -> dict[str, ChainSpec]:
        """Walk each figure-class branch out of the body into a chain spec."""
        classify = cls.__body_classify(body)
        if classify is None:
            return {}
        by_id = {n.id: n for n in body.nodes if isinstance(n, ActionNodeBlob)}
        chains: dict[str, ChainSpec] = {}
        for branch in StageSpecs.FIGURE_BRANCHES:
            head_id = cls.__switch_target(body, classify.id, branch.figure_kind)
            head = by_id.get(head_id) if head_id else None
            if head is None or head.family not in _MODEL_FAMILIES:
                continue
            steps = ChainWalker.walk(body.transitions, by_id, head, _MODEL_FAMILIES)
            if steps:
                chains[branch.slot] = ChainSpec(family=head.family, steps=steps)
        # Bridge classified -> uniform: a switch BACK to uniform reads the single VLM chain from
        # figure_describe_vlm, which no classified branch produces. Mirror the first classified VLM
        # branch onto that slot so the switch keeps a real chain instead of silently falling to the
        # stock describe default. The classified assembler ignores the extra slot and the classified
        # view lists only the per-branch slots, so it stays invisible until the mode actually flips.
        cls.__mirror_uniform_vlm_slot(chains)
        return chains

    @classmethod
    def __mirror_uniform_vlm_slot(cls, chains: dict[str, ChainSpec]) -> None:
        """Copy the first classified VLM branch onto the uniform VLM slot when it is absent.

        Collapsing several distinct per-class VLM chains onto uniform's single slot is inherently
        lossy (the model holds one uniform chain), so the FIRST visual branch in routing order is
        the canonical carry-over — a documented choice, never a silent drop to the default.
        """
        if cls._UNIFORM_VLM_SLOT in chains:
            return
        for branch in StageSpecs.FIGURE_BRANCHES:
            if branch.family == "vlm" and branch.slot in chains:
                chains[cls._UNIFORM_VLM_SLOT] = chains[branch.slot].model_copy(deep=True)
                return

    @classmethod
    def __derive_uniform(cls, body: GroupNodeBlob) -> tuple[str, dict[str, ChainSpec]]:
        """Walk the single treatment chain out of a uniform body into its slot.

        The treatment is told from the chain's family: a VLM chain (describe) reads back into the
        ``figure_describe_vlm`` slot, an OCR chain (read text) into ``scanned_text_ocr``. VLM is
        checked first so a describe body is never mis-read as ocr.

        Returns:
            tuple[str, dict[str, ChainSpec]]: The treatment (``ocr``/``vlm``) and the single-slot
            chain map (empty when the body carries no provider chain).
        """
        for family, treatment, slot in (
            ("vlm", "vlm", cls._UNIFORM_VLM_SLOT),
            ("ocr", "ocr", cls._UNIFORM_OCR_SLOT),
        ):
            by_id = {
                n.id: n for n in body.nodes if isinstance(n, ActionNodeBlob) and n.family == family
            }
            if not by_id:
                continue
            head = ChainWalker.head(body.transitions, by_id, {family})
            steps = ChainWalker.walk(body.transitions, by_id, head, {family})
            if steps:
                chain = ChainSpec(family=family, steps=steps)
                return treatment, cls.__spread_uniform_chain(treatment, slot, chain)
        return "ocr", {}

    @classmethod
    def __spread_uniform_chain(
        cls, treatment: str, uniform_slot: str, chain: ChainSpec
    ) -> dict[str, ChainSpec]:
        """Mirror the single uniform chain onto every slot a later mode switch will read.

        A uniform body carries ONE chain under its uniform slot, but switching to CLASSIFIED reads
        the per-class branch slots instead. For a VLM treatment those slots differ from the uniform
        one, so the chain is mirrored onto every classified VLM branch — without this, switching
        uniform(vlm) -> classified routes every visual class to the zero-spend skip, silently
        dropping the user's VLM chain. An OCR treatment already shares its slot with the classified
        OCR branch, so no mirroring is needed.
        """
        slots: dict[str, ChainSpec] = {uniform_slot: chain}
        if treatment == "vlm":
            for branch in StageSpecs.FIGURE_BRANCHES:
                if branch.family == "vlm":
                    slots[branch.slot] = chain.model_copy(deep=True)
        return slots

    @classmethod
    def __linear_chain(
        cls, blob: GroupNodeBlob, ordered: list[NodeBlob], family: str, default_kind: str
    ) -> ChainSpec:
        """Read a chain-capable linear stage back as a chain (parse / embed).

        A single provider round-trips to a 1-step ChainSpec; a missing stage yields the stock 1-step
        default so a re-enable starts from a valid provider.

        Args:
            blob (GroupNodeBlob): The blob whose top-level transitions carry the escalation edges.
            ordered (list[NodeBlob]): The topologically ordered nodes.
            family (str): The registry family whose nodes form the chain (``parser`` / ``embed``).
            default_kind (str): The stock kind used when the stage is absent from the blob.

        Returns:
            ChainSpec: The stage's chain (family + ordered steps with their score thresholds).
        """
        nodes = {n.id: n for n in ordered if isinstance(n, ActionNodeBlob) and n.family == family}
        if not nodes:
            return ChainSpec(family=family, steps=[ChainStep(kind=default_kind)])
        head = ChainWalker.head(blob.transitions, nodes, {family})
        return ChainSpec(
            family=family, steps=ChainWalker.walk(blob.transitions, nodes, head, {family})
        )

    @classmethod
    def __embed_chain(cls, blob: GroupNodeBlob, ordered: list[NodeBlob]) -> ChainSpec:
        """The embed chain, every legacy single-provider step migrated to the dense/sparse slots.

        A pre-slots ``bge_server`` / ``openai_compatible`` step becomes ``(embed, dense_sparse)``
        with the equivalent slots (EmbedLegacyMigration), so a stored blob heals to the slot node.
        """
        chain = cls.__linear_chain(blob, ordered, "embed", DENSE_SPARSE_KIND)
        steps = []
        for step in chain.steps:
            kind, config = EmbedLegacyMigration.step(step.kind, dict(step.config))
            steps.append(step.model_copy(update={"kind": kind, "config": config}))
        return ChainSpec(family=chain.family, steps=steps)

    @classmethod
    def __switch_target(cls, body: GroupNodeBlob, classify_id: str, figure_kind: str) -> str | None:
        """The head node a classifier when_equals edge routes a figure class to."""
        for transition in body.transitions:
            if (
                transition.from_node_id == classify_id
                and isinstance(transition.condition, WhenEquals)
                and transition.condition.equals == figure_kind
            ):
                return transition.to_node_id
        return None


__all__ = ["StateReader"]
