# ====== Code Summary ======
# SearchTopology — the stock search TOPOLOGIES a collection's search blob starts from: the minimal
# fusion chain (normalize → encode → retrieve(hybrid) → hydrate → deliver(hits)), the same chain with
# a cross-encoder rerank, with a query transform (rewrite, HyDE) spliced in, and the dense-only
# variant. Each is a validation-passing GroupNodeBlob; SearchPipeline exposes them and maps its
# creation presets onto them.

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import FromNode, FromRunInput, Transition
from shared_libs.pipelines.build import ActionNodeBlob, GroupNodeBlob


class SearchTopology:
    """Static builder of the stock search topologies (default, rerank, rewrite, HyDE, dense-only)."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("SearchTopology is a static-only class and cannot be instantiated.")

    @classmethod
    def default_blob(cls) -> GroupNodeBlob:
        """
        The stock search pipeline — the blob a new collection's search editor opens on.

        The minimal P1 graph: normalize the query → encode it with the collection's embedder →
        retrieve a hybrid candidate pool → hydrate + rank the hits → deliver the SearchResult. A
        single linear OnSuccess chain; the fuse/rerank/post-process stages join as later phases.

        Returns:
            GroupNodeBlob: The serialised default topology (nodes, transitions, bindings).
        """
        # 1. The five nodes of the smallest viable search graph (empty config = every default).
        nodes = [
            ActionNodeBlob(id="normalize", family="query", kind="normalize"),
            ActionNodeBlob(id="encode", family="encode", kind="collection"),
            ActionNodeBlob(id="retrieve", family="retrieve", kind="hybrid"),
            ActionNodeBlob(id="hydrate", family="postprocess", kind="hydrate"),
            ActionNodeBlob(id="deliver", family="deliver", kind="hits"),
        ]

        # 2. The linear control flow (OnSuccess is the Transition default).
        transitions = [
            Transition(from_node_id="normalize", to_node_id="encode"),
            Transition(from_node_id="encode", to_node_id="retrieve"),
            Transition(from_node_id="retrieve", to_node_id="hydrate"),
            Transition(from_node_id="hydrate", to_node_id="deliver"),
        ]

        # 3. The data wiring — run inputs at the edges, node-to-node along the spine.
        bindings = {
            "normalize": {
                "query": FromRunInput(field_name="query"),
                "filters": FromRunInput(field_name="filters"),
            },
            "encode": {
                "spec": FromNode(node_id="normalize", field_name="spec"),
                "contract": FromRunInput(field_name="contract"),
            },
            "retrieve": {
                "spec": FromNode(node_id="normalize", field_name="spec"),
                "encoded": FromNode(node_id="encode", field_name="encoded"),
            },
            "hydrate": {
                "candidates": FromNode(node_id="retrieve", field_name="candidates"),
                "spec": FromNode(node_id="normalize", field_name="spec"),
            },
            "deliver": {
                "ranked": FromNode(node_id="hydrate", field_name="ranked"),
                "query": FromRunInput(field_name="query"),
            },
        }
        return GroupNodeBlob(
            id="search_pipeline", nodes=nodes, transitions=transitions, bindings=bindings
        )

    @classmethod
    def rerank_blob(cls) -> GroupNodeBlob:
        """
        The fusion + cross-encoder rerank search topology — the canonical "rerank on" blob.

        The stock ``default_blob`` fusion chain with ONE node inserted between retrieve and hydrate:
        normalize → encode → retrieve → RERANK → hydrate → deliver. The rerank node re-scores the
        fused pool's top candidates with the in-stack cross-encoder and emits a plain CandidateSet,
        so the hydrate node still does the ranking + top_k cut, its Consumes unchanged. This is the
        blob the UI's rerank toggle stores; the reranker config stays in the blob (the user never
        edits it). A single linear OnSuccess chain — no tuning.

        Returns:
            GroupNodeBlob: The serialised fusion + rerank topology (nodes, transitions, bindings).
        """
        # 1. The fusion chain's nodes plus the cross-encoder rerank node (empty config = defaults).
        nodes = [
            ActionNodeBlob(id="normalize", family="query", kind="normalize"),
            ActionNodeBlob(id="encode", family="encode", kind="collection"),
            ActionNodeBlob(id="retrieve", family="retrieve", kind="hybrid"),
            ActionNodeBlob(id="rerank", family="rerank", kind="cross_encoder"),
            ActionNodeBlob(id="hydrate", family="postprocess", kind="hydrate"),
            ActionNodeBlob(id="deliver", family="deliver", kind="hits"),
        ]

        # 2. The linear control flow — rerank slots in between retrieve and hydrate.
        transitions = [
            Transition(from_node_id="normalize", to_node_id="encode"),
            Transition(from_node_id="encode", to_node_id="retrieve"),
            Transition(from_node_id="retrieve", to_node_id="rerank"),
            Transition(from_node_id="rerank", to_node_id="hydrate"),
            Transition(from_node_id="hydrate", to_node_id="deliver"),
        ]

        # 3. The data wiring — rerank reads the fused pool from retrieve + the query text from
        #    normalize; hydrate's candidates are rebound onto rerank's re-scored output.
        bindings = {
            "normalize": {
                "query": FromRunInput(field_name="query"),
                "filters": FromRunInput(field_name="filters"),
            },
            "encode": {
                "spec": FromNode(node_id="normalize", field_name="spec"),
                "contract": FromRunInput(field_name="contract"),
            },
            "retrieve": {
                "spec": FromNode(node_id="normalize", field_name="spec"),
                "encoded": FromNode(node_id="encode", field_name="encoded"),
            },
            "rerank": {
                "candidates": FromNode(node_id="retrieve", field_name="candidates"),
                "spec": FromNode(node_id="normalize", field_name="spec"),
            },
            "hydrate": {
                "candidates": FromNode(node_id="rerank", field_name="candidates"),
                "spec": FromNode(node_id="normalize", field_name="spec"),
            },
            "deliver": {
                "ranked": FromNode(node_id="hydrate", field_name="ranked"),
                "query": FromRunInput(field_name="query"),
            },
        }
        return GroupNodeBlob(
            id="search_pipeline", nodes=nodes, transitions=transitions, bindings=bindings
        )

    @classmethod
    def _query_transform_blob(cls, family: str, kind: str) -> GroupNodeBlob:
        """
        The stock chain with ONE query-transform node spliced between normalize and encode.

        Shared spine of ``rewrite_blob`` and ``hyde_blob`` (they differ only in the node kind): a
        QuerySpec→QuerySpec transform sits at ``qnode`` (normalize → QNODE → encode → …). The splice
        is the one extra step vs rerank — the normalised spec has THREE downstream consumers
        (encode, retrieve, hydrate), so all three are repointed onto the transform's output; the
        transform itself reads the spec from normalize. The node is provider-hosted and OFF by
        default (never in ``default_blob``); its empty config carries the endpoint defaults until the
        user sets real per-collection values. It degrades to the original query on any failure.

        Args:
            family (str): The transform node's family (``query``).
            kind (str): The transform node's kind (``rewrite`` or ``hyde``).

        Returns:
            GroupNodeBlob: The serialised topology with the query transform spliced in.
        """
        qnode = kind
        # 1. The default nodes plus the query-transform node (empty config = endpoint defaults).
        nodes = [
            ActionNodeBlob(id="normalize", family="query", kind="normalize"),
            ActionNodeBlob(id=qnode, family=family, kind=kind),
            ActionNodeBlob(id="encode", family="encode", kind="collection"),
            ActionNodeBlob(id="retrieve", family="retrieve", kind="hybrid"),
            ActionNodeBlob(id="hydrate", family="postprocess", kind="hydrate"),
            ActionNodeBlob(id="deliver", family="deliver", kind="hits"),
        ]

        # 2. The linear control flow — the transform slots in between normalize and encode.
        transitions = [
            Transition(from_node_id="normalize", to_node_id=qnode),
            Transition(from_node_id=qnode, to_node_id="encode"),
            Transition(from_node_id="encode", to_node_id="retrieve"),
            Transition(from_node_id="retrieve", to_node_id="hydrate"),
            Transition(from_node_id="hydrate", to_node_id="deliver"),
        ]

        # 3. The data wiring — the transform reads normalize.spec; EVERY former normalize.spec
        #    consumer (encode, retrieve, hydrate) is repointed onto the transform's output spec.
        bindings = {
            "normalize": {
                "query": FromRunInput(field_name="query"),
                "filters": FromRunInput(field_name="filters"),
            },
            qnode: {"spec": FromNode(node_id="normalize", field_name="spec")},
            "encode": {
                "spec": FromNode(node_id=qnode, field_name="spec"),
                "contract": FromRunInput(field_name="contract"),
            },
            "retrieve": {
                "spec": FromNode(node_id=qnode, field_name="spec"),
                "encoded": FromNode(node_id="encode", field_name="encoded"),
            },
            "hydrate": {
                "candidates": FromNode(node_id="retrieve", field_name="candidates"),
                "spec": FromNode(node_id=qnode, field_name="spec"),
            },
            "deliver": {
                "ranked": FromNode(node_id="hydrate", field_name="ranked"),
                "query": FromRunInput(field_name="query"),
            },
        }
        return GroupNodeBlob(
            id="search_pipeline", nodes=nodes, transitions=transitions, bindings=bindings
        )

    @classmethod
    def rewrite_blob(cls) -> GroupNodeBlob:
        """
        The stock chain with the LLM query-rewrite node spliced in — the canonical "rewrite on" blob.

        normalize → REWRITE → encode → retrieve → hydrate → deliver. The rewrite node replaces the
        spec's text with an LLM-strengthened query; encode/retrieve/hydrate all read the rewritten
        spec. This is the blob the UI's rewrite toggle stores; the provider config lives in the
        blob (set per collection). It degrades to the original query on any provider failure.

        Returns:
            GroupNodeBlob: The serialised rewrite topology (nodes, transitions, bindings).
        """
        return cls._query_transform_blob("query", "rewrite")

    @classmethod
    def hyde_blob(cls) -> GroupNodeBlob:
        """
        The stock chain with the HyDE node spliced in — the canonical "HyDE on" blob.

        normalize → HYDE → encode → retrieve → hydrate → deliver. The HyDE node appends a
        hypothetical answer passage to the spec's text so encode embeds the richer text;
        retrieve/hydrate read the enriched spec. This is the blob the UI's HyDE toggle stores; the
        provider config lives in the blob (set per collection). It degrades to the original query on
        any provider failure.

        Returns:
            GroupNodeBlob: The serialised HyDE topology (nodes, transitions, bindings).
        """
        return cls._query_transform_blob("query", "hyde")

    @classmethod
    def dense_only_blob(cls) -> GroupNodeBlob:
        """
        The DENSE-ONLY search topology — pure semantic retrieval, no lexical axis.

        The stock ``default_blob`` with the normalize node configured to default a target-less query
        to the dense (semantic) content vector only — the sparse BM25 axis is never queried for a
        plain query. Same linear spine (normalize → encode → retrieve → hydrate → deliver); the only
        difference is ``normalize.content_modalities = "semantic"``. Pick it for a dense-only
        embedder or a pure-meaning retrieval profile; an explicit per-query targets list still wins.

        Returns:
            GroupNodeBlob: The serialised dense-only topology (nodes, transitions, bindings).
        """
        # 1. Start from the stock blob and narrow the normalize node's default content modalities.
        blob = cls.default_blob()
        for node in blob.nodes:
            if node.id == "normalize":
                node.config = {**dict(node.config or {}), "content_modalities": "semantic"}
        return blob


__all__ = ["SearchTopology"]
