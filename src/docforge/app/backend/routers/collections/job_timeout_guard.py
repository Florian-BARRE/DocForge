# ====== Code Summary ======
# JobTimeoutGuard — keeps a collection's job_timeout_seconds within the worker's hard ceiling
# (WORKER_JOB_TIMEOUT_MAX_SECONDS). A value above it used to be stored and then failed every job of
# the collection at start; it is now refused when it is saved (create, PATCH, dry_run included) with
# a 422 that names the ceiling, and the contract schema the UI form is rendered from carries the
# ceiling as its ``maximum`` so the form shows and enforces the bound before any request.

# ====== Standard Library Imports ======
from typing import Any

# ====== Third-Party Library Imports ======
from fastapi import HTTPException

# The contract property the ceiling bounds.
_JOB_TIMEOUT_FIELD = "job_timeout_seconds"


class JobTimeoutGuard:
    """Static guard of a collection's job timeout against the deployment's job-timeout ceiling."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("JobTimeoutGuard is a static-only class and cannot be instantiated.")

    @staticmethod
    def assert_within(job_timeout_seconds: float | None, ceiling_seconds: float) -> None:
        """
        Refuse a job timeout above the ceiling (None = inherit the default, always accepted).

        Args:
            job_timeout_seconds (float | None): The requested per-collection job timeout.
            ceiling_seconds (float): The worker's hard ceiling (WORKER_JOB_TIMEOUT_MAX_SECONDS).

        Raises:
            HTTPException: 422 naming the ceiling when the value exceeds it.
        """
        if job_timeout_seconds is None or job_timeout_seconds <= ceiling_seconds:
            return
        raise HTTPException(
            status_code=422,
            detail=(
                f"job_timeout_seconds={job_timeout_seconds:g} exceeds this deployment's job-timeout "
                f"ceiling of {ceiling_seconds:g} seconds (WORKER_JOB_TIMEOUT_MAX_SECONDS): use at "
                f"most {ceiling_seconds:g}, or raise the ceiling for the API and the worker."
            ),
        )

    @staticmethod
    def annotate(config_schema: dict[str, Any], ceiling_seconds: float) -> dict[str, Any]:
        """
        Return the contract JSON schema with the ceiling as the job timeout's ``maximum``.

        Args:
            config_schema (dict[str, Any]): The contract's JSON schema (``model_json_schema()``).
            ceiling_seconds (float): The worker's hard ceiling.

        Returns:
            dict[str, Any]: A copy whose ``job_timeout_seconds`` property (and each of its
                ``anyOf`` numeric branches) carries ``maximum``; unchanged when the property is absent.
        """
        # 1. Copy the two levels touched so the caller's (cached) schema is never mutated.
        properties = dict(config_schema.get("properties", {}))
        prop = properties.get(_JOB_TIMEOUT_FIELD)
        if prop is None:
            return config_schema
        prop = dict(prop)

        # 2. An optional float is an anyOf [number, null]: bound the number branch, and the property
        #    itself so a form reading the top level sees it too.
        if "anyOf" in prop:
            prop["anyOf"] = [
                {**branch, "maximum": ceiling_seconds} if branch.get("type") == "number" else branch
                for branch in prop["anyOf"]
            ]
        prop["maximum"] = ceiling_seconds
        properties[_JOB_TIMEOUT_FIELD] = prop
        return {**config_schema, "properties": properties}


__all__ = ["JobTimeoutGuard"]
