# ====== Code Summary ======
# The engine counts the ForEach items a fail-soft terminal absorbed. A body whose provider chain fails
# and routes OnFailure to a FAIL_SOFT_TERMINAL node survives without a value: the item's group record
# carries the absorbed failure, the ForEach record counts those items by error class name, and the run
# still succeeds — unless the ForEach's max_failed_ratio is exceeded, which fails it with the counts
# (ItemFailureLimitExceeded). A fallback step that succeeds is not a failure.

# ====== Standard Library Imports ======
import asyncio

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import (
    ActionNode,
    ForEach,
    FromGroupInput,
    FromNode,
    Group,
    ItemFailureReport,
    NodeOutput,
    NodeStatus,
    OnFailure,
    OnSuccess,
    Transition,
)
from shared_libs.pipelines.engine import FlowEngine

# ====== Local Project Imports ======
from .conftest import Cfg, Doc, DocIn, DocOut, Empty


class LengthLimitError(Exception):
    """Stands in for a provider's 'output hit max_tokens' error."""


class ProviderTimeoutError(Exception):
    """Stands in for a provider timeout."""


class DocsOut(NodeOutput):
    docs: list[Doc]


class Lister(ActionNode):
    KIND = "test_itemfail_lister"
    NAME = "L"
    SUMMARY = "s"
    Config = Cfg
    Consumes = Empty
    Produces = DocsOut

    def __init__(self, id: str, config: Cfg, labels: list[str]) -> None:
        super().__init__(id, config)
        self._labels = labels

    async def run(self, data: Empty) -> DocsOut:
        return DocsOut(docs=[Doc(text=label) for label in self._labels])


class Step(ActionNode):
    """A provider step: ``length`` / ``timeout`` raise, ``first-only`` fails on the first step only."""

    KIND = "test_itemfail_step"
    NAME = "S"
    SUMMARY = "s"
    Config = Cfg
    Consumes = DocIn
    Produces = DocOut

    def __init__(self, id: str, config: Cfg, fallback: bool = False) -> None:
        super().__init__(id, config)
        self._fallback = fallback

    async def run(self, data: DocIn) -> DocOut:
        if data.doc.text == "length":
            raise LengthLimitError("finish_reason=length")
        if data.doc.text == "timeout":
            raise ProviderTimeoutError("read timeout")
        if data.doc.text == "first-only" and not self._fallback:
            raise ProviderTimeoutError("first provider down")
        return DocOut(doc=Doc(text=f"ok:{data.doc.text}"))


class SoftTerminal(ActionNode):
    """The fail-soft terminal: an empty value, the item survives."""

    KIND = "test_itemfail_soft"
    NAME = "T"
    SUMMARY = "s"
    FAIL_SOFT_TERMINAL = True
    Config = Cfg
    Consumes = DocIn
    Produces = DocOut

    async def run(self, data: DocIn) -> DocOut:
        return DocOut(doc=Doc(text=""))


def _graph(labels: list[str], max_failed_ratio: float | None = None) -> Group:
    """lister → ForEach(step_0 →fail→ step_1 →fail→ soft) — a two-provider fail-soft chain."""
    face = {"doc": FromGroupInput(field_name="doc")}
    body = Group(
        id="body",
        children=[
            Step(id="step_0", config=Cfg()),
            Step(id="step_1", config=Cfg(), fallback=True),
            SoftTerminal(id="soft", config=Cfg()),
        ],
        transitions=[
            Transition(from_node_id="step_0", to_node_id="step_1", condition=OnFailure()),
            Transition(from_node_id="step_1", to_node_id="soft", condition=OnFailure()),
        ],
        bindings={"step_0": face, "step_1": face, "soft": face},
    )
    loop = ForEach(
        id="loop",
        body=body,
        over=FromNode(node_id="list", field_name="docs"),
        item_field="doc",
        max_failed_ratio=max_failed_ratio,
    )
    return Group(
        id="root",
        children=[Lister(id="list", config=Cfg(), labels=labels), loop],
        transitions=[Transition(from_node_id="list", to_node_id="loop", condition=OnSuccess())],
    )


def _loop_record(record):
    return next(child for child in record.children if child.node_id == "loop")


def test_absorbed_items_are_counted_by_error_type_and_the_run_succeeds() -> None:
    labels = ["a", "length", "timeout", "length", "first-only"]

    output, record = asyncio.run(FlowEngine().execute(_graph(labels), {}))

    assert output is not None and record.status == NodeStatus.SUCCESS
    summary = _loop_record(record).item_failures
    assert summary is not None
    # "first-only" recovered on step_1: a successful fallback is not a failure.
    assert (summary.items, summary.failed) == (5, 3)
    assert summary.by_error_type == {"LengthLimitError": 2, "ProviderTimeoutError": 1}
    items = _loop_record(record).children
    assert items[1].absorbed_failure.error_type == "LengthLimitError"
    assert items[4].absorbed_failure is None


def test_a_run_without_absorbed_items_carries_no_summary() -> None:
    _, record = asyncio.run(FlowEngine().execute(_graph(["a", "first-only"]), {}))

    assert _loop_record(record).item_failures is None
    assert ItemFailureReport.from_record(record) is None


@pytest.mark.parametrize(("ratio", "fails"), [(0.5, True), (0.6, False), (None, False)])
def test_max_failed_ratio_fails_the_foreach_with_the_counts(ratio, fails) -> None:
    labels = ["a", "length", "timeout", "length", "b"]  # 3/5 = 0.6 absorbed

    output, record = asyncio.run(FlowEngine().execute(_graph(labels, ratio), {}))

    loop = _loop_record(record)
    assert (output is None) is fails
    if fails:
        assert loop.status == NodeStatus.FAILED
        assert loop.error.error_type == "ItemFailureLimitExceeded"
        assert "3/5 items failed" in loop.error.message
        assert loop.item_failures.failed == 3


def test_the_report_folds_summaries_per_root_stage() -> None:
    _, record = asyncio.run(FlowEngine().execute(_graph(["length", "b"]), {}))

    report = ItemFailureReport.from_record(record)

    assert report == {"loop": {"items": 2, "failed": 1, "by_error_type": {"LengthLimitError": 1}}}


def test_a_ratio_outside_zero_one_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="max_failed_ratio"):
        _graph(["a"], max_failed_ratio=1.5)


def test_a_fail_soft_terminal_reached_without_a_failed_step_counts_as_unknown() -> None:
    """A terminal wired on a success edge (no shipped stage does it) still counts, as UnknownFailure."""
    face = {"doc": FromGroupInput(field_name="doc")}
    body = Group(
        id="body",
        children=[Step(id="step_0", config=Cfg()), SoftTerminal(id="soft", config=Cfg())],
        transitions=[Transition(from_node_id="step_0", to_node_id="soft", condition=OnSuccess())],
        bindings={"step_0": face, "soft": face},
    )
    loop = ForEach(
        id="loop", body=body, over=FromNode(node_id="list", field_name="docs"), item_field="doc"
    )
    graph = Group(
        id="root",
        children=[Lister(id="list", config=Cfg(), labels=["a"]), loop],
        transitions=[Transition(from_node_id="list", to_node_id="loop", condition=OnSuccess())],
    )

    _, record = asyncio.run(FlowEngine().execute(graph, {}))

    summary = _loop_record(record).item_failures
    assert (summary.failed, summary.by_error_type) == (1, {"UnknownFailure": 1})
