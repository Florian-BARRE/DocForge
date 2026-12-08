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


def _run_on(stage: str, summary: ItemFailureSummary | None) -> NodeExecutionRecord:
    loop = NodeExecutionRecord(
        node_id=stage,
        kind="foreach",
        status=NodeStatus.SUCCESS,
        duration_ms=1,
        item_failures=summary,
    )
    return NodeExecutionRecord(
        node_id="root", kind="group", status=NodeStatus.SUCCESS, duration_ms=1, children=[loop]
    )


def _full_run_warning() -> str:
    """The warning a full run left: 65/104 chunk-metadata items absorbed."""
    summary = ItemFailureSummary.of(104, ["LengthFinishReasonError"] * 65)
    return RunWarnings.reason(SimpleNamespace(chunks=[1]), _run_on("meta_chunk_loop", summary))


def test_a_replay_after_the_absorbing_stage_keeps_its_warning() -> None:
    """Replay from embed / metagen_document: the chunks still lack their values — warning kept."""
    previous = _full_run_warning()

    reason = RunWarnings.replay_reason(
        previous, SimpleNamespace(chunks=[1]), _run_on("embed", None), {"embed", "deliver"}
    )

    assert reason == previous


def test_a_replay_that_reruns_the_stage_recomputes_its_sentence() -> None:
    previous = _full_run_warning()
    rerun = _run_on("meta_chunk_loop", ItemFailureSummary.of(104, ["X"] * 3))

    reason = RunWarnings.replay_reason(
        previous, SimpleNamespace(chunks=[1]), rerun, {"meta_chunk_loop", "embed"}
    )

    assert (
        reason == "3 of 104 items of stage 'meta_chunk_loop' failed and kept no value "
        "(see the job's item failures for the causes)."
    )


def test_a_clean_rerun_of_the_stage_clears_the_warning() -> None:
    reason = RunWarnings.replay_reason(
        _full_run_warning(),
        SimpleNamespace(chunks=[1]),
        _run_on("meta_chunk_loop", None),
        {"meta_chunk_loop", "embed"},
    )

    assert reason is None


def test_a_replay_keeps_an_upstream_stage_and_adds_a_downstream_one() -> None:
    downstream = _run_on("meta_doc_loop", ItemFailureSummary.of(1, ["X"]))

    reason = RunWarnings.replay_reason(
        _full_run_warning(), SimpleNamespace(chunks=[]), downstream, {"meta_doc_loop"}
    )

    assert reason.startswith(ZERO_CHUNK_WARNING)
    assert "stage 'meta_chunk_loop'" in reason and "stage 'meta_doc_loop'" in reason
    assert reason.index("meta_chunk_loop") < reason.index("meta_doc_loop")
