# ====== Code Summary ======
# FailureBreadcrumb walks only FAILED subtrees: a failed leaf under a SUCCESS group was recovered (an
# OnFailure fallback, a fail-soft terminal) and never stopped the run. A ForEach failed by its
# max_failed_ratio is therefore named itself, not the first absorbed provider error of an item.

# ====== Internal Project Imports ======
from runner.breadcrumb import FailureBreadcrumb

from shared_libs.pipelines.base import ErrorInfo, NodeExecutionRecord, NodeStatus


def _record(node_id, status, error=None, children=()) -> NodeExecutionRecord:
    return NodeExecutionRecord(
        node_id=node_id,
        kind="k",
        status=status,
        duration_ms=1.0,
        error=ErrorInfo(error_type=error, message="m") if error else None,
        children=list(children),
    )


def test_a_foreach_past_its_limit_is_named_not_an_absorbed_leaf() -> None:
    absorbed_item = _record(
        "body[0]",
        NodeStatus.SUCCESS,
        children=[
            _record("gen_0", NodeStatus.FAILED, "LengthFinishReasonError"),
            _record("skip", NodeStatus.SUCCESS),
        ],
    )
    loop = _record("loop", NodeStatus.FAILED, "ItemFailureLimitExceeded", [absorbed_item])
    root = _record("root", NodeStatus.FAILED, children=[_record("prep", NodeStatus.SUCCESS), loop])

    crumb = FailureBreadcrumb.from_record(root)

    assert (crumb.node_id, crumb.error_type) == ("loop", "ItemFailureLimitExceeded")


def test_a_failed_item_still_points_at_its_failed_leaf() -> None:
    item = _record(
        "body[2]", NodeStatus.FAILED, children=[_record("gen_0", NodeStatus.FAILED, "X")]
    )
    loop = _record("loop", NodeStatus.FAILED, "ForEachError", [item])
    root = _record("root", NodeStatus.FAILED, children=[loop])

    crumb = FailureBreadcrumb.from_record(root)

    assert (crumb.node_id, crumb.error_type, crumb.item_index) == ("gen_0", "X", 2)
