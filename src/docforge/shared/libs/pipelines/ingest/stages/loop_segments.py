# ====== Code Summary ======
# LoopSegmentBuilder — the segments of the per-item LOOP stages of an ingestion blob: enrich
# (figure_extract → per-figure ForEach → enrich_apply), metagen (prep → per-request ForEach → apply)
# and the contextualize stack (one node per simple method, prep → per-prompt ForEach → apply for the
# llm method). Each loop body is built by its own body builder; this layer only lays the prep, the
# loop and the apply out with their internal edges. SegmentBuilder calls it for these stages.

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import FromNode, Transition
from shared_libs.pipelines.build.blob import ActionNodeBlob, ForEachNodeBlob
from shared_libs.pipelines.ingest.nodes.metagen.base import MetagenOnError

# ====== Local Project Imports ======
from .contextualize_body import ContextualizeBodyBuilder
from .contextualize_stack import ContextualizeStack
from .enrich_body import EnrichBodyBuilder
from .metagen_body import MetagenBodyBuilder
from .segment import Segment
from .state import ChainSpec, PipelineState


class LoopSegmentBuilder:
    """Static builder of the per-item loop stage segments (enrich, metagen, contextualize)."""

    logger = loggerplusplus.bind(identifier="LoopSegmentBuilder")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("LoopSegmentBuilder is a static-only class and cannot be instantiated.")

    @classmethod
    def enrich(cls, state: PipelineState) -> Segment:
        """The enrich segment: figure_extract → per_figure loop → enrich_apply."""
        nodes = [
            ActionNodeBlob(id="extract", family="enrich", kind="figure_extract"),
            ForEachNodeBlob(
                id="per_figure",
                over=FromNode(node_id="extract", field_name="figures"),
                item_field="figure",
                # Read off the enrich stage config: raising it parallelises the paid VLM/OCR calls
                # for image-heavy docs (the bounded transient retry absorbs the extra 429 pressure).
                max_concurrency=state.figure_concurrency,
                body=EnrichBodyBuilder.build(
                    state.classify_config,
                    state.chains,
                    state.figure_enrich_mode,
                    state.uniform_treatment,
                ),
            ),
            ActionNodeBlob(id="apply", family="enrich", kind="enrich_apply"),
        ]
        transitions = [
            Transition(from_node_id="extract", to_node_id="per_figure"),
            Transition(from_node_id="per_figure", to_node_id="apply"),
        ]
        return Segment(
            key="enrich",
            head="extract",
            exits=["apply"],
            nodes=nodes,
            transitions=transitions,
            output=FromNode(node_id="apply", field_name="ir"),
        )

    @classmethod
    def metagen(
        cls,
        key: str,
        prefix: str,
        prep_kind: str,
        apply_kind: str,
        output_field: str,
        prep_config: dict,
        chain: ChainSpec,
    ) -> Segment:
        """A metagen stage: prep → ForEach(structgen chain [+ skip]) → apply (mirrors ``enrich``).

        The prep emits one GenerationRequest per call group; the ForEach runs the structgen chain
        per request (a fail-soft skip terminal or a propagating failure per the stage's on_error);
        the apply merges the produced values back. ``max_concurrency`` and ``on_error`` are read off
        the prep config — the stage-execution knobs the assembler shapes the loop/body with.
        """
        prep_id, loop_id, apply_id = f"{prefix}_prep", f"{prefix}_loop", f"{prefix}_apply"
        nodes = [
            ActionNodeBlob(id=prep_id, family="metagen", kind=prep_kind, config=dict(prep_config)),
            ForEachNodeBlob(
                id=loop_id,
                over=FromNode(node_id=prep_id, field_name="requests"),
                item_field="request",
                max_concurrency=int(prep_config.get("max_concurrency", 4)),
                max_failed_ratio=prep_config.get("max_failed_ratio"),
                body=MetagenBodyBuilder.build(chain, cls.__on_error(prep_config)),
            ),
            ActionNodeBlob(id=apply_id, family="metagen", kind=apply_kind),
        ]
        transitions = [
            Transition(from_node_id=prep_id, to_node_id=loop_id),
            Transition(from_node_id=loop_id, to_node_id=apply_id),
        ]
        return Segment(
            key=key,
            head=prep_id,
            exits=[apply_id],
            nodes=nodes,
            transitions=transitions,
            output=FromNode(node_id=apply_id, field_name=output_field),
        )

    @staticmethod
    def __on_error(prep_config: dict) -> MetagenOnError:
        """The stage's fail policy read off the prep config (defaults to the fail-soft skip)."""
        raw = prep_config.get("on_error")
        return MetagenOnError(raw) if raw else MetagenOnError.SKIP_FIELDS

    @classmethod
    def contextualize(cls, state: PipelineState) -> Segment:
        """The ordered contextualize stack segment — simple methods are one node, llm externalises.

        A simple method (doc_meta, breadcrumb, sliding) is a single node. The llm method emits a
        prep → ForEach(over=prep.prompts, item=prompt, generic-llm chain [+ keep_raw]) → apply, with
        internal prep→loop and loop→apply edges; each slot's ``tail`` is then chained onto the next
        slot's ``head``. The chunks spine is threaded centrally by the assembler off each ``output``.
        """
        positions = ContextualizeStack.positions(state)
        nodes: list = []
        transitions: list[Transition] = []
        # 1. Emit each slot's node(s) + its own internal transitions.
        for position in positions:
            if not position.is_llm:
                nodes.append(
                    ActionNodeBlob(
                        id=position.head_id,
                        family="contextualize",
                        kind=position.method.kind,
                        config=dict(position.method.config),
                    )
                )
                continue
            nodes.append(
                ActionNodeBlob(
                    id=position.head_id,
                    family="contextualize",
                    kind="llm",
                    config=dict(position.method.config),
                )
            )
            nodes.append(
                ForEachNodeBlob(
                    id=position.loop_id,
                    over=FromNode(node_id=position.head_id, field_name="prompts"),
                    item_field="prompt",
                    max_concurrency=int(position.method.config.get("max_concurrency", 4)),
                    max_failed_ratio=position.method.config.get("max_failed_ratio"),
                    body=ContextualizeBodyBuilder.build(position.chain, position.on_error),
                )
            )
            nodes.append(
                ActionNodeBlob(id=position.apply_id, family="contextualize", kind="llm_apply")
            )
            transitions.append(
                Transition(from_node_id=position.head_id, to_node_id=position.loop_id)
            )
            transitions.append(
                Transition(from_node_id=position.loop_id, to_node_id=position.apply_id)
            )
        # 2. Chain each slot's tail onto the next slot's head.
        for previous, current in zip(positions, positions[1:], strict=False):
            transitions.append(
                Transition(from_node_id=previous.tail_id, to_node_id=current.head_id)
            )
        return Segment(
            key="contextualize",
            head=positions[0].head_id,
            exits=[positions[-1].tail_id],
            nodes=nodes,
            transitions=transitions,
            output=positions[-1].output,
        )


__all__ = ["LoopSegmentBuilder"]
