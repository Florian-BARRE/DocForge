# ====== Code Summary ======
# RunWarnings — the DONE document's warning: zero chunks, and/or the items a fail-soft stage absorbed
# (counts and stage only, never an exception class or a message); a clean run gives None so a re-run
# clears an old warning.

# ====== Standard Library Imports ======
from types import SimpleNamespace

# ====== Internal Project Imports ======
from jobs.ingest.run_warnings import ZERO_CHUNK_WARNING, RunWarnings

from shared_libs.pipelines.base import ItemFailureSummary, NodeExecutionRecord, NodeStatus


def _record(summary: ItemFailureSummary | None) -> NodeExecutionRecord:
    loop = NodeExecutionRecord(
        node_id="meta_chunk_loop",
        kind="foreach",
        status=NodeStatus.SUCCESS,
        duration_ms=1,
        item_failures=summary,
    )
    return NodeExecutionRecord(
        node_id="root", kind="group", status=NodeStatus.SUCCESS, duration_ms=1, children=[loop]
    )


def test_absorbed_items_give_a_warning_without_class_names() -> None:
    summary = ItemFailureSummary.of(104, ["LengthFinishReasonError"] * 65)

    reason = RunWarnings.reason(SimpleNamespace(chunks=[1]), _record(summary))

    assert reason.startswith("65 of 104 items of stage 'meta_chunk_loop' failed and kept no value")
    assert "LengthFinishReasonError" not in reason


def test_zero_chunks_and_absorbed_items_are_both_reported() -> None:
    summary = ItemFailureSummary.of(3, ["X"])

    reason = RunWarnings.reason(SimpleNamespace(chunks=[]), _record(summary))

    assert reason.startswith(ZERO_CHUNK_WARNING) and "1 of 3 items" in reason


def test_a_clean_run_has_no_warning() -> None:
    assert RunWarnings.reason(SimpleNamespace(chunks=[1]), _record(None)) is None
    assert RunWarnings.reason(SimpleNamespace(chunks=[1]), None) is None
