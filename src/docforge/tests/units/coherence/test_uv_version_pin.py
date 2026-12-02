# ====== Code Summary ======
# Coherence guard — every `astral-sh/setup-uv` step of every workflow installs one exact uv release.
# Without a `version` input, setup-uv installs the latest uv: a new release can change what
# `uv lock --check` accepts (a new lock revision, a resolver fix) and turn the gate red with no
# change in the repository. Each step passes `version: ${{ env.UV_VERSION }}`, and each workflow that
# calls setup-uv sets `UV_VERSION` at workflow level to the same `X.Y.Z` (docs/dependencies.md).
# Serviceless: parses YAML.

# ====== Standard Library Imports ======
import pathlib
import re
from typing import Any

# ====== Third-Party Library Imports ======
import pytest
import yaml

# tests/units/coherence/<this> → parents[3] is src/docforge; its parents[1] is the repo root.
_SRC_ROOT = pathlib.Path(__file__).resolve().parents[3]
_REPO_ROOT = _SRC_ROOT.parents[1]
_WORKFLOWS = sorted((_REPO_ROOT / ".github" / "workflows").glob("*.yml"))

_SETUP_UV = "astral-sh/setup-uv@"
_VERSION_INPUT = "${{ env.UV_VERSION }}"
_EXACT_RELEASE = re.compile(r"^\d+\.\d+\.\d+$")


def _load(path: pathlib.Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _setup_uv_steps(workflow: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every setup-uv step of a workflow, with the job it belongs to."""
    found = []
    for job_name, job in (workflow.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            if str(step.get("uses", "")).startswith(_SETUP_UV):
                found.append((job_name, step))
    return found


_USERS = [path for path in _WORKFLOWS if _setup_uv_steps(_load(path))]


# ====== Tests ======
def test_some_workflow_installs_uv() -> None:
    # Guards the guard: a renamed action or a moved folder must not leave the tests below vacuous.
    assert _USERS, "no workflow calls astral-sh/setup-uv: the scan found nothing to check"


@pytest.mark.parametrize("path", _USERS, ids=lambda p: p.name)
def test_every_setup_uv_step_takes_the_pinned_version(path: pathlib.Path) -> None:
    unpinned = [
        job
        for job, step in _setup_uv_steps(_load(path))
        if (step.get("with") or {}).get("version") != _VERSION_INPUT
    ]
    assert not unpinned, f"{path.name}: setup-uv without `version: {_VERSION_INPUT}` in {unpinned}"


@pytest.mark.parametrize("path", _USERS, ids=lambda p: p.name)
def test_uv_version_is_an_exact_release(path: pathlib.Path) -> None:
    version = str((_load(path).get("env") or {}).get("UV_VERSION", ""))
    assert _EXACT_RELEASE.match(version), (
        f"{path.name}: workflow-level env UV_VERSION is {version!r}, not an exact X.Y.Z release"
    )


def test_every_workflow_pins_the_same_uv() -> None:
    versions = {path.name: (_load(path).get("env") or {}).get("UV_VERSION") for path in _USERS}
    assert len(set(versions.values())) == 1, f"UV_VERSION differs between workflows: {versions}"
