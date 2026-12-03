# ====== Code Summary ======
# SearchPipeline — the class that TIES the search pipeline together: it declares which node families
# compose it, triggers their registration, is the origin of the palette the UI is populated from,
# and exposes the stock topologies (built by SearchTopology) and the creation presets that select
# them. It is the search analog of IngestPipeline: same engine, same builder, same validator — only
# the families, run inputs and default blob differ.

# ====== Internal Project Imports ======
import shared_libs.pipelines.search.nodes  # noqa: F401 — registers the search node families
from shared_libs.pipelines.base import IoSlot
from shared_libs.pipelines.build import GroupNodeBlob
from shared_libs.pipelines.introspection import (
    ArtefactCatalog,
    FamilyCatalog,
    GraphMechanics,
    Palette,
    PipelinePreset,
)
from shared_libs.pipelines.registry import NodeRegistry
from shared_libs.pipelines.validation import PaletteScopeValidator

# ====== Local Project Imports ======
from .topologies import SearchTopology


class SearchPipeline:
    """Static entry point of the search pipeline — its families, its palette, its topology."""

    # The families a search pipeline is assembled from, in stage order; deliver is the reused
    # capability family shared with ingestion (its ``hits`` kind).
    FAMILIES = (
        "query",
        "encode",
        "retrieve",
        "fuse",
        "rerank",
        "postprocess",
        "deliver",
    )

    # Per-family kind allowlist for SHARED families: ``deliver`` is reused by ingestion, so its
    # palette view must be scoped to search's own terminal kind (``hits``) — otherwise ingestion's
    # ``bundle`` would leak into the search palette. Exclusive families stay unrestricted.
    FAMILY_KINDS: dict[str, set[str]] = {"deliver": {"hits"}}

    # The artefacts the RUN hands to the graph — the sources a FromRunInput binding can target.
    RUN_INPUTS = (
        IoSlot(
            name="query",
            artefact_type="RawQuery",
            description="The caller's raw query: text, requested top_k and retrieval flags.",
        ),
        IoSlot(
            name="filters",
            artefact_type="QueryFilters",
            description="The caller's raw field → value filter map applied to the retrieval.",
        ),
        IoSlot(
            name="contract",
            artefact_type="SearchContract",
            description=(
                "The collection's search contract: its identity, its own embedder (kind + config) "
                "and its filterable field names."
            ),
        ),
    )

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("SearchPipeline is a static-only class and cannot be instantiated.")

    @classmethod
    def palette(cls, full: bool = False) -> Palette:
        """
        The UI palette of the search pipeline — every block available to assemble it.

        Mirrors IngestPipeline.palette: the default palette carries only the families (each node
        with its full describe() card); the FULL palette adds the graph-level vocabulary (run
        inputs, mechanics, artefacts) for the advanced, headless design surface.

        Args:
            full (bool): When True, also fill run_inputs, mechanics and artefacts.

        Returns:
            Palette: One FamilyCatalog per family; the advanced blocks when ``full``.
        """
        # 1. The families every consumer needs (node cards: labels, config schema, I/O). A shared
        #    family is scoped to this pipeline kind's own kinds via the FAMILY_KINDS allowlist.
        families = [
            FamilyCatalog.from_family(family, cls.FAMILY_KINDS.get(family))
            for family in cls.FAMILIES
            if family in NodeRegistry.families()
        ]
        if not full:
            return Palette(families=families)

        # 2. The advanced blocks — the graph-editing vocabulary, described on demand only. No
        #    stage-action union is passed: search has no stage rail, so mechanics.stage_actions
        #    stays empty (edit_operations still surface — graph edits are pipeline-agnostic).
        return Palette(
            families=families,
            run_inputs=list(cls.RUN_INPUTS),
            mechanics=GraphMechanics.describe(),
            artefacts=ArtefactCatalog.describe(),
        )

    @classmethod
    def allowed_kinds(cls) -> dict[str, set[str]]:
        """
        The (family → kinds) map a valid built search graph may use — the palette scope.

        Resolved from ``FAMILIES`` (the families search is built from) and ``FAMILY_KINDS`` (the
        per-family scoping for the shared ``deliver`` family → ``hits``). Admits the future
        ``SELECTABLE=False`` placeholder kinds registered under search families, so a valid graph is
        never rejected for a legitimately registered kind. Fed to ``PaletteScopeValidator`` at the
        write boundary.

        Returns:
            dict[str, set[str]]: Family → the set of kinds a search graph may contain.
        """
        return PaletteScopeValidator.resolve(cls.FAMILIES, cls.FAMILY_KINDS)

    # ---------------------- Stock topologies ---------------------- #
    # The blobs themselves are built by SearchTopology; these entry points keep the pipeline the one
    # facade callers (routes, presets, health) reach them through.
    @classmethod
    def default_blob(cls) -> GroupNodeBlob:
        """The stock search pipeline — see ``SearchTopology.default_blob``."""
        return SearchTopology.default_blob()

    @classmethod
    def rerank_blob(cls) -> GroupNodeBlob:
        """The fusion + cross-encoder rerank topology — see ``SearchTopology.rerank_blob``."""
        return SearchTopology.rerank_blob()

    @classmethod
    def rewrite_blob(cls) -> GroupNodeBlob:
        """The LLM query-rewrite topology — see ``SearchTopology.rewrite_blob``."""
        return SearchTopology.rewrite_blob()

    @classmethod
    def hyde_blob(cls) -> GroupNodeBlob:
        """The HyDE topology — see ``SearchTopology.hyde_blob``."""
        return SearchTopology.hyde_blob()

    @classmethod
    def dense_only_blob(cls) -> GroupNodeBlob:
        """The dense-only (semantic) topology — see ``SearchTopology.dense_only_blob``."""
        return SearchTopology.dense_only_blob()

    # The creation presets this pipeline offers for the collection's SEARCH blob — each a curated,
    # validation-passing stock topology (a starting point, NOT a new engine). The first entry is the
    # default. Provider-hosted query transforms (rewrite/HyDE) stay OFF in every preset.
    _PRESETS: tuple[tuple[str, str, str, bool], ...] = (
        (
            "hybrid",
            "Hybrid (dense + sparse)",
            "The stock search: fuse the dense (semantic) and sparse (lexical) content vectors with "
            "RRF for the most robust recall. The balanced default for most collections.",
            True,
        ),
        (
            "hybrid_rerank",
            "Hybrid + rerank",
            "Hybrid retrieval followed by a cross-encoder rerank of the top candidates (in-stack "
            "reranker) for higher precision at the top of the list. Costs an extra rerank pass per "
            "query.",
            False,
        ),
        (
            "dense_only",
            "Dense only (semantic)",
            "Pure semantic retrieval on the dense vector — the sparse BM25 axis is never queried for "
            "a plain query. Pick it for a dense-only embedder or a pure-meaning profile.",
            False,
        ),
    )

    # name -> the builder method that assembles its stock blob (resolved server-side, not UI-sent).
    _PRESET_BLOBS: dict[str, str] = {
        "hybrid": "default_blob",
        "hybrid_rerank": "rerank_blob",
        "dense_only": "dense_only_blob",
    }

    @classmethod
    def presets(cls) -> list[PipelinePreset]:
        """
        The discoverable creation presets of the search pipeline (name + label + rationale).

        Carries only the metadata a schema-driven UI / the MCP needs to OFFER the choice — the blob
        each selects is resolved server-side by ``preset_blob``. The default preset is flagged.

        Returns:
            list[PipelinePreset]: One entry per offered preset, in display order.
        """
        return [
            PipelinePreset(name=name, label=label, description=description, is_default=is_default)
            for name, label, description, is_default in cls._PRESETS
        ]

    @classmethod
    def preset_blob(cls, preset: str | None) -> GroupNodeBlob:
        """
        The stock search blob a creation preset selects.

        An unknown or omitted preset falls back to the default (``hybrid``, == ``default_blob``).

        Args:
            preset (str | None): The preset name, or None for the default.

        Returns:
            GroupNodeBlob: The selected stock search topology.
        """
        method_name = cls._PRESET_BLOBS.get(preset or "hybrid", "default_blob")
        return getattr(cls, method_name)()


__all__ = ["SearchPipeline"]
