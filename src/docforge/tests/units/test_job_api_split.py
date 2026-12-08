# ====== Code Summary ======
# Structure guard of the JobApi split: every unit of ``apis/jobs/`` stays within the 400-line
# budget, and the ``JobApi`` facade delegates each public method to exactly one split class (same
# callable, so SQL and behaviour are the ones the characterization goldens pin).

# ====== Standard Library Imports ======
import inspect
from pathlib import Path

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.apis import jobs
from shared_libs.services.db.postgresql.apis.job_api import JobApi

MAX_LINES = 400
JOBS_DIR = Path(jobs.__file__).parent
SPLIT_CLASSES = [
    jobs.JobLifecycleApi,
    jobs.JobLookupApi,
    jobs.JobStageEventApi,
    jobs.WorkerHeartbeatApi,
    jobs.JobUsageApi,
    jobs.JobTraceRetentionApi,
    jobs.JobReaperApi,
    jobs.JobListingApi,
    jobs.JobDashboardApi,
    jobs.JobWaitApi,
    jobs.JobItemFailuresApi,
]


@pytest.mark.parametrize("path", sorted(JOBS_DIR.glob("*.py")), ids=lambda p: p.name)
def test_unit_stays_within_line_budget(path: Path) -> None:
    """No unit of apis/jobs/ grows past the 400-line budget."""
    assert len(path.read_text(encoding="utf-8").splitlines()) <= MAX_LINES


def test_every_public_method_is_owned_by_exactly_one_split_class() -> None:
    """Each JobApi method resolves to one split class's method."""
    own = {name for name, _ in inspect.getmembers(JobApi, callable) if not name.startswith("__")}
    owners: dict[str, list[str]] = {}
    for cls in SPLIT_CLASSES:
        for name, _ in inspect.getmembers(cls, callable):
            if not name.startswith("__"):
                owners.setdefault(name, []).append(cls.__name__)
    # Every public method is exposed; private helpers only as far as callers use them.
    assert {n for n in owners if not n.startswith("_")} <= own
    assert own <= set(owners)
    assert all(len(classes) == 1 for classes in owners.values())
    for name in own:
        assert getattr(JobApi, name) == getattr(getattr(jobs, owners[name][0]), name)


def test_job_api_stays_static_only() -> None:
    """The facade keeps the original no-instantiation guard."""
    with pytest.raises(TypeError):
        JobApi()
