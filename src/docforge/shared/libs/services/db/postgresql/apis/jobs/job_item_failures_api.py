# ====== Code Summary ======
# JobItemFailuresApi — writes a run's absorbed ForEach item failures onto its job row
# (``job.item_failures``): per root stage, the items run, the items a fail-soft terminal absorbed and
# their counts by exception class name. Written with the execution tree, so a done, a failed and a
# replayed run all record it; a run that absorbed nothing writes NULL (a re-run clears old counts).

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ItemFailureReport, NodeExecutionRecord

from ...tables import Job


class JobItemFailuresApi:
    """Static data-access API: the job's absorbed item-failure counts."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("JobItemFailuresApi is a static-only class and cannot be instantiated.")

    @staticmethod
    async def record_item_failures(
        session: AsyncSession, job_id: uuid.UUID, record: NodeExecutionRecord
    ) -> dict | None:
        """
        Store the run's per-stage item-failure counts on the job (NULL when none was absorbed).

        Args:
            session (AsyncSession): The active DB session.
            job_id (uuid.UUID): The job the run belongs to.
            record (NodeExecutionRecord): The run's outermost execution record.

        Returns:
            dict | None: What was stored (root stage → counts), None when nothing was absorbed.
        """
        report = ItemFailureReport.from_record(record)
        await session.execute(update(Job).where(Job.id == job_id).values(item_failures=report))
        return report


__all__ = ["JobItemFailuresApi"]
