# ====== Code Summary ======
# Segment — one stage's contribution to an ingestion blob: its nodes, its internal transitions, the
# EXITS the next stage is wired from, the single ``output`` Binding that anchors its downstream
# consumers, and any internal node bindings the stage owns (a chain's per-step consumed face). Built
# by SegmentBuilder (linear and chain stages) and LoopSegmentBuilder (per-item loop stages), then
# flattened and bound by the assembler.

# ====== Standard Library Imports ======
from dataclasses import dataclass, field

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import Binding


@dataclass(frozen=True)
class Segment:
    """One stage's contribution to the blob: its ordered nodes, transitions and downstream anchor.

    A segment exposes ``exits`` (not a single tail): the node ids the next stage must be wired
    from. A stock single-node stage has ``exits == [its node]``; a chain occupying a stage slot
    may expose several exits, one per provider step that can be the one that ran. ``output`` is the
    SINGLE source of truth for the stage's downstream anchor — a plain ``FromNode`` for a stock
    stage, the chain's best-first ``FromFirst`` for a chain — so exits and the convergence binding
    can never drift. ``bindings`` carries the stage's own internal node bindings (a chain's per-step
    consumed face); the spine/cross-stage bindings are threaded centrally by the assembler.

    Attributes:
        key (str): The stage key this segment realises.
        head (str): The node id an incoming edge routes into.
        exits (list[str]): The node ids the next stage is wired from.
        nodes (list): The segment's nodes (action / foreach blobs).
        transitions (list): The segment's internal transitions.
        output (Binding): The downstream anchor of the stage (FromNode or FromFirst).
        bindings (dict[str, dict]): The stage's own internal node bindings.
    """

    key: str
    head: str
    exits: list[str]
    nodes: list
    transitions: list
    output: Binding
    bindings: dict[str, dict] = field(default_factory=dict)


__all__ = ["Segment"]
