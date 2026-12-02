# ====== Code Summary ======
# CHARACTERIZATION of ``ingest_document`` when the claim is REFUSED: ``jobs.mark_running`` is a
# conditional PENDING → RUNNING update and answers False when the job is no longer pending (a cancel
# committed between the dequeue read and the claim). The worker must stop right there: no document
# write, no run, no terminal write over the cancel. The race itself is proven against a real Postgres
# in tests/db/test_job_claim_race_execution.py.

# ====== Third-Party Library Imports ======
import pytest
from characterization_ingest_harness import IngestHarness


@pytest.fixture
def make_harness(monkeypatch, jobs_core, jobs_replay, jobs_cancellation):
    """Factory of a wired IngestHarness (every patch is undone by monkeypatch at teardown)."""

    def _make(**options) -> IngestHarness:
        return IngestHarness(monkeypatch, jobs_core, jobs_replay, jobs_cancellation, **options)

    return _make


async def test_refused_claim_stops_before_any_work(make_harness) -> None:
    harness = make_harness(claimed=False)

    await harness.run_ingest()

    # Only the dequeue read and the refused claim: the document is not flipped to PROCESSING, nothing
    # is rehydrated or run, and no terminal write (DONE, FAILED, CANCELLED) touches the cancelled row.
    assert harness.calls == ["jobs.get", "jobs.mark_running"]
