# ====== Code Summary ======
# JobWait — why and until when a WAITING ingestion job is parked. Served on a job (``JobStatus.wait``)
# and on its document's detail (``DocumentDetail.wait``), only while the status is ``waiting``.

# ====== Standard Library Imports ======
from datetime import datetime

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field


class JobWait(BaseModel):
    """
    Why and until when a WAITING job is parked; it resumes by itself at ``resume_at``.

    Attributes:
        reason (str): The fixed reason code: ``provider_quota`` (the account's quota for the model
            is used up until its window resets), ``provider_busy`` (the provider is overloaded and
            asked for a delay) or ``schedule_window`` (the collection's allowed hours are closed);
            ``unknown`` for a code the server does not know.
        resume_at (datetime | None): When the job is due again (UTC).
        since (datetime | None): When the job's first wait started; a job waiting longer than the
            wait ceiling (14 days) fails as ``provider_quota_wait_expired``.
        count (int): How many times the job waited, this wait included.
        stage (str | None): The pipeline stage the job stopped in.
        scope (dict[str, str]): What the wait is about — a closed set: ``model`` (a model name),
            ``dimension`` (``requests`` or ``tokens``) and ``window`` (``minute`` or ``day``).
    """

    reason: str = Field(description="Why the job waits — a fixed reason code.")
    resume_at: datetime | None = Field(
        default=None, description="When the job is due again (UTC); it resumes by itself."
    )
    since: datetime | None = Field(default=None, description="When the job's first wait started.")
    count: int = Field(default=1, description="How many times the job waited, this wait included.")
    stage: str | None = Field(default=None, description="The pipeline stage the job stopped in.")
    scope: dict[str, str] = Field(
        default_factory=dict,
        description="What the wait is about — model, dimension and window only, never a URL or a key.",
    )
