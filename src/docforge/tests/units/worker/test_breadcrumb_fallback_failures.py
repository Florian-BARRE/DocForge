# ====== Code Summary ======
# When a failing node fell through to a fallback (an OnFailure edge: the next parser of a chain) that
# failed too, the job error names EVERY attempt in run order (docling's memory kill, then the
# pp_structure sidecar's disconnect), while the structured columns keep pointing at the first failure.
# Fan-out items are side by side, never fallbacks of one another, and a failure recovered earlier in
# the walk is neither the cause nor a fallback of a later one.

# ====== Internal Project Imports ======
from runner.breadcrumb import FailureBreadcrumb

from shared_libs.pipelines.base import ErrorInfo, NodeExecutionRecord, NodeStatus


def _record(node_id, status, error=None, children=(), kind="k", message="m"):
    return NodeExecutionRecord(
        node_id=node_id,
        kind=kind,
        status=status,
        duration_ms=1.0,
        error=ErrorInfo(error_type=error, message=message) if error else None,
        children=list(children),
    )


def _parse_chain(*steps: NodeExecutionRecord) -> NodeExecutionRecord:
    intake = _record("intake", NodeStatus.SUCCESS)
    return _record("root", NodeStatus.FAILED, children=[intake, *steps])


def test_a_failed_fallback_is_cited_after_the_first_failure() -> None:
    root = _parse_chain(
        _record(
            "parse_0",
            NodeStatus.FAILED,
            "ParseMemoryExceededError",
            kind="docling",
            message="parse_memory_exceeded: 5726 MiB over its 5529 MiB limit",
        ),
        _record(
            "parse_1",
            NodeStatus.FAILED,
            "RemoteProtocolError",
            kind="pp_structure",
            message="Server disconnected without sending a response.",
        ),
    )

    crumb = FailureBreadcrumb.from_record(root)

    # The structured columns are unchanged: the first failure.
    assert (crumb.node_id, crumb.node_kind, crumb.error_type) == (
        "parse_0",
        "docling",
        "ParseMemoryExceededError",
    )
    assert crumb.reason == (
        "parse_0 (docling): ParseMemoryExceededError: parse_memory_exceeded: 5726 MiB over its "
        "5529 MiB limit; then fallback parse_1 (pp_structure): RemoteProtocolError: Server "
        "disconnected without sending a response."
    )


def test_every_failed_fallback_of_a_longer_chain_is_cited_in_order() -> None:
    root = _parse_chain(
        _record("parse_0", NodeStatus.FAILED, "A"),
        _record("parse_1", NodeStatus.FAILED, "B"),
        _record("parse_2", NodeStatus.FAILED, "C"),
    )

    crumb = FailureBreadcrumb.from_record(root)

    assert [f.node_id for f in crumb.fallbacks] == ["parse_1", "parse_2"]
    assert crumb.reason.count("; then fallback ") == 2


def test_a_fallback_failure_nested_in_a_group_is_found() -> None:
    stage = _record(
        "parse",
        NodeStatus.FAILED,
        children=[
            _record("parse_0", NodeStatus.FAILED, "A"),
            _record("parse_1", NodeStatus.FAILED, "B"),
        ],
    )

    crumb = FailureBreadcrumb.from_record(_parse_chain(stage))

    assert crumb.node_id == "parse_0"
    assert [f.node_id for f in crumb.fallbacks] == ["parse_1"]


def test_a_lone_failure_has_no_fallback() -> None:
    crumb = FailureBreadcrumb.from_record(_parse_chain(_record("parse_0", NodeStatus.FAILED, "A")))

    assert crumb.fallbacks == []
    assert crumb.reason == "parse_0 (k): A: m"


def test_failed_items_of_a_fan_out_are_not_fallbacks() -> None:
    loop = _record(
        "loop",
        NodeStatus.FAILED,
        "ForEachError",
        children=[
            _record(
                "body[0]", NodeStatus.FAILED, children=[_record("gen", NodeStatus.FAILED, "X")]
            ),
            _record(
                "body[1]", NodeStatus.FAILED, children=[_record("gen", NodeStatus.FAILED, "Y")]
            ),
        ],
    )

    crumb = FailureBreadcrumb.from_record(_parse_chain(loop))

    assert (crumb.node_id, crumb.error_type, crumb.item_index) == ("gen", "X", 0)
    assert crumb.fallbacks == []


def test_a_failure_recovered_earlier_is_not_the_cause_of_a_later_one() -> None:
    """docling failed, pp_structure answered, then chunk failed: the cause is chunk, alone."""
    root = _parse_chain(
        _record("parse_0", NodeStatus.FAILED, "ParseMemoryExceededError"),
        _record("parse_1", NodeStatus.SUCCESS),
        _record("chunk", NodeStatus.FAILED, "ValueError"),
    )

    crumb = FailureBreadcrumb.from_record(root)

    assert (crumb.node_id, crumb.error_type, crumb.fallbacks) == ("chunk", "ValueError", [])


def test_a_skipped_step_breaks_the_fallback_run() -> None:
    root = _parse_chain(
        _record("parse_0", NodeStatus.FAILED, "A"),
        _record("optional", NodeStatus.SKIPPED, "B"),
        _record("parse_1", NodeStatus.FAILED, "C"),
    )

    crumb = FailureBreadcrumb.from_record(root)

    assert (crumb.node_id, crumb.fallbacks) == ("parse_1", [])
