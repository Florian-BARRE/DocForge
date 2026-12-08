# ====== Code Summary ======
# JobErrorDisclosure — serves a job's stored failure (``job.error``) on every read path that a
# read_text caller reaches (job list, job detail, a document's failure reason). The worker stores
# "<ExcType>: <message>" with credentials stripped; a provider message echoes the deployment topology
# (sidecar URLs, host:port, request paths) and arbitrary provider text. A read_technical caller keeps
# that text for diagnosis; any other caller gets the public category of the failure, derived from the
# stored class name only, with the job id as its reference in the logs. Stored rows are unchanged:
# the rule is applied at read time, so old rows follow it too.

# ====== Standard Library Imports ======
from typing import TypeVar

# ====== Third-Party Library Imports ======
from pydantic import BaseModel

# ====== Local Project Imports ======
from ..auth import AuthPrincipal
from .failure_classifier import FailureCategoryClassifier
from .failure_disclosure import FailureDisclosure

_Model = TypeVar("_Model", bound=BaseModel)


class JobErrorDisclosure:
    """Static helper serving a job error as raw text (read_technical) or as its public category."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        """Block instantiation — this is a static-only helper class."""
        raise TypeError("JobErrorDisclosure is a static-only class and cannot be instantiated.")

    @staticmethod
    def public_error(error_type: str | None, job_id: str, status: str | None = None) -> str:
        """
        The public form of a job failure: its category label, the category and the job reference.

        Args:
            error_type (str | None): The stored failure class name (``job.error_type``).
            job_id (str): The job's id, the reference that finds the detail in the worker logs.
            status (str | None): The job's status value (a cancelled job reads ``cancelled``).

        Returns:
            str: e.g. ``"A provider the pipeline calls could not be reached. [provider_unreachable]
            (reference: job <id>)"``.
        """
        category = FailureCategoryClassifier.from_error_type(error_type, status)
        return FailureDisclosure.public_text(
            f"{category.label} [{category.value}]", f"job {job_id}"
        )

    @classmethod
    def for_principal(
        cls,
        error: str | None,
        *,
        error_type: str | None,
        job_id: str,
        status: str | None,
        principal: AuthPrincipal,
    ) -> str | None:
        """
        Serve a job error as the caller may see it.

        Args:
            error (str | None): The stored failure message (None when the job did not fail).
            error_type (str | None): The stored failure class name.
            job_id (str): The job's id.
            status (str | None): The job's status value.
            principal (AuthPrincipal): The authenticated caller.

        Returns:
            str | None: None without an error, the stored text minus its credentials for a
            read_technical caller, else the public category sentence.
        """
        # 1. Nothing failed — nothing to serve.
        if error is None:
            return None
        # 2. One rule for every failure text the API serves.
        return FailureDisclosure.for_principal(
            error, cls.public_error(error_type, job_id, status), principal, reference=None
        )

    @classmethod
    def shape(cls, model: _Model, principal: AuthPrincipal) -> _Model:
        """
        Return a job model whose ``error`` field (and ``item_failures`` breakdown, when the model has
        one) is served as the caller may see it.

        Args:
            model (BaseModel): A response model carrying ``error``, ``error_type``, ``status`` and
                ``job_id``.
            principal (AuthPrincipal): The authenticated caller.

        Returns:
            BaseModel: The same model when nothing changes, else a copy with the served error.
        """
        # 1. Only copy when the served error actually differs.
        error = getattr(model, "error", None)
        served = cls.for_principal(
            error,
            error_type=getattr(model, "error_type", None),
            job_id=str(getattr(model, "job_id", "")),
            status=getattr(model, "status", None),
            principal=principal,
        )
        update: dict = {} if served == error else {"error": served}
        # 2. The item-failure warning keeps its exception class names for read_technical only.
        item_failures = getattr(model, "item_failures", None)
        if item_failures is not None and not FailureDisclosure.sees_raw(principal):
            update["item_failures"] = item_failures.for_principal(principal)
        return model.model_copy(update=update) if update else model


__all__ = ["JobErrorDisclosure"]
