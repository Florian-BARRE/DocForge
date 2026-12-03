# ====== Code Summary ======
# SegmentBuilder — turns a PipelineState into the ordered list of stage SEGMENTS the assembler
# flattens and binds (a Segment is one stage's contribution, see segment.py). A stock stage is one
# node with a plain FromNode output; a provider stage may be a scored fallback CHAIN (parse today)
# whose exits are every step and whose output is a best-first FromFirst — so a chain can occupy a
# linear stage slot without any downstream consumer changing. The per-item loop stages (enrich,
# metagen, contextualize) are laid out by LoopSegmentBuilder. Keeping this layer here (segments)
# apart from the spine-threading (assembler) keeps each file to one responsibility.

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import FromNode, Transition
from shared_libs.pipelines.build.blob import ActionNodeBlob
from shared_libs.pipelines.build.chain import ChainFragmentBuilder, ChainStepSpec

# ====== Local Project Imports ======
from .loop_segments import LoopSegmentBuilder
from .segment import Segment
from .state import PipelineState


class SegmentBuilder:
    """Static builder of the ordered stage segments of an ingestion blob from a PipelineState."""

    logger = loggerplusplus.bind(identifier="SegmentBuilder")

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("SegmentBuilder is a static-only class and cannot be instantiated.")

    @classmethod
    def all(cls, state: PipelineState) -> list[Segment]:
        """
        Build the ordered segment of every ENABLED stage, in canonical run order.

        Args:
            state (PipelineState): The canonical pipeline state to lay out.

        Returns:
            list[Segment]: The stage segments, in the order they run.
        """
        segments = [cls.__intake(state), cls.__parse(state)]
        if state.language_on:
            segments.append(
                cls.__single(
                    "language", "language", "docmeta", "language", state.language_config, "ir"
                )
            )
        if state.render_on:
            segments.append(
                cls.__single(
                    "render", "figures", "render", "figure_render", state.render_config, "ir"
                )
            )
        if state.enrich_on:
            segments.append(LoopSegmentBuilder.enrich(state))
        segments.append(
            cls.__single(
                "chunk", "chunk", "chunker", state.chunker_kind, state.chunker_config, "chunks"
            )
        )
        if state.stack:
            segments.append(LoopSegmentBuilder.contextualize(state))
        if state.metachunk_on:
            segments.append(
                LoopSegmentBuilder.metagen(
                    "metagen_chunk",
                    "meta_chunk",
                    "chunk_prep",
                    "chunk_apply",
                    "chunks",
                    state.metachunk_config,
                    state.metachunk_chain,
                )
            )
        if state.metadoc_on:
            segments.append(
                LoopSegmentBuilder.metagen(
                    "metagen_document",
                    "meta_doc",
                    "document_prep",
                    "document_apply",
                    "meta",
                    state.metadoc_config,
                    state.metadoc_chain,
                )
            )
        if state.embed_on:
            segments.append(cls.__embed(state))
        segments.append(cls.__single("deliver", "bundle", "deliver", "bundle", {}, "bundle"))
        return segments

    @classmethod
    def __single(
        cls,
        key: str,
        node_id: str,
        family: str,
        kind: str,
        config: dict,
        output_field: str,
        bindings: dict[str, dict] | None = None,
    ) -> Segment:
        """A one-node stage segment (parse, render, chunk, metagen, embed, deliver)."""
        node = ActionNodeBlob(id=node_id, family=family, kind=kind, config=dict(config))
        return Segment(
            key=key,
            head=node_id,
            exits=[node_id],
            nodes=[node],
            transitions=[],
            output=FromNode(node_id=node_id, field_name=output_field),
            bindings=bindings or {},
        )

    @classmethod
    def __intake(cls, state: PipelineState) -> Segment:
        """The fixed 5-node intake chain (probe → admit → convert → pdf_probe → address)."""
        spec = [
            ("probe", "intake", "format_probe"),
            ("admit", "intake", "admission"),
            ("convert", "converter", "gotenberg"),
            ("pdf_probe", "intake", "pdf_probe"),
            ("address", "intake", "content_address"),
        ]
        nodes = [
            ActionNodeBlob(
                id=nid, family=fam, kind=kind, config=dict(state.intake_configs.get(nid, {}))
            )
            for nid, fam, kind in spec
        ]
        ids = [nid for nid, _, _ in spec]
        chain = [
            Transition(from_node_id=a, to_node_id=b) for a, b in zip(ids, ids[1:], strict=False)
        ]
        return Segment(
            key="intake",
            head="probe",
            exits=["address"],
            nodes=nodes,
            transitions=chain,
            output=FromNode(node_id="address", field_name="ingest"),
        )

    @classmethod
    def __parse(cls, state: PipelineState) -> Segment:
        """The parser stage — a 1-step chain is a lone ``parse`` node; >1 step is a scored chain."""
        chain = state.parse_chain
        source = {"source": FromNode(node_id="address", field_name="ingest")}
        # 1. A single provider stays exactly the stock lone node (byte-identical default).
        if len(chain.steps) == 1:
            step = chain.steps[0]
            return cls.__single(
                "parse",
                "parse",
                "parser",
                step.kind,
                dict(step.config),
                "ir",
                bindings={"parse": dict(source)},
            )
        # 2. A fallback chain — the shared builder emits the escalation edges + best-first output.
        fragment = ChainFragmentBuilder.build(
            prefix="parse",
            family="parser",
            steps=[
                ChainStepSpec(kind=s.kind, config=dict(s.config), score_below=s.score_below)
                for s in chain.steps
            ],
            step_inputs=source,
            output_field="ir",
            scored=True,
        )
        return Segment(
            key="parse",
            head=fragment.heads[0],
            exits=fragment.exits,
            nodes=fragment.nodes,
            transitions=fragment.transitions,
            output=fragment.output,
            bindings=fragment.bindings,
        )

    @classmethod
    def __embed(cls, state: PipelineState) -> Segment:
        """The embedder stage — a 1-step chain is a lone ``embed`` node; >1 step is a chain.

        Embed is NON-scored: the fragment escalates on failure only (no ScoreBelow). Unlike parse,
        the consumed face (the chunks spine + contract) depends on which chunks-spine stages are
        enabled, so it is NOT known here — the assembler threads it onto every step id centrally.
        """
        chain = state.embed_chain
        # 1. A single provider stays exactly the stock lone node (byte-identical default).
        if len(chain.steps) == 1:
            step = chain.steps[0]
            return cls.__single(
                "embed", "embed", "embed", step.kind, dict(step.config), "embeddings"
            )
        # 2. A failure-only fallback chain — scored=False, so no ScoreBelow edges are emitted.
        fragment = ChainFragmentBuilder.build(
            prefix="embed",
            family="embed",
            steps=[
                ChainStepSpec(kind=s.kind, config=dict(s.config), score_below=s.score_below)
                for s in chain.steps
            ],
            step_inputs={},
            output_field="embeddings",
            scored=False,
        )
        return Segment(
            key="embed",
            head=fragment.heads[0],
            exits=fragment.exits,
            nodes=fragment.nodes,
            transitions=fragment.transitions,
            output=fragment.output,
        )


__all__ = ["SegmentBuilder"]
