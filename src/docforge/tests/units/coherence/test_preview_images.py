# ====== Code Summary ======
# Coherence guard — .github/workflows/preview-images.yml builds preview images and NOTHING else.
# The workflow exists to try an unpublished version on an instance: it must stay manual, behind the
# gate, push only `preview-<sha7>[-cpu|-gpu]` tags, and never reach what a release does (moving
# `:latest`, publishing the SDK to PyPI, creating a tag or a GitHub release). Each test below locks
# one of those paths shut, so loosening one is a red unit test, not a review remark. It also checks
# that its image matrix mirrors the release one (same Dockerfiles, contexts, TORCH_VARIANT) and that
# every third-party action of every workflow is pinned by commit SHA. Serviceless: parses YAML.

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
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"
_PREVIEW = _WORKFLOWS / "preview-images.yml"
_RELEASE = _WORKFLOWS / "release-sdk.yml"

# The images a preview ships (the owner's decision: app, mcp, worker, bge, paddle; CPU and GPU).
_PREVIEW_IMAGES = {
    ("app", ""),
    ("mcp", ""),
    ("worker", "-cpu"),
    ("worker", "-gpu"),
    ("bge-server", "-cpu"),
    ("bge-server", "-gpu"),
    ("paddle-server", "-cpu"),
    ("paddle-server", "-gpu"),
}
_ALLOWED_JOB_PERMISSIONS = {"contents": "read", "packages": "write"}
_PREVIEW_TAG_LINE = 'echo "PREVIEW_TAG=preview-${COMMIT_SHA:0:7}${SUFFIX}" >> "$GITHUB_ENV"'
_PINNED_ACTION = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
# Text that would mean a release path slipped in (PyPI, OIDC, retag, tag or release creation).
_FORBIDDEN_TEXT = (
    "pypi",
    "id-token",
    "imagetools",
    "latest=true",
    "gh release",
    "git tag",
    "git push",
    "releases",
)


def _load(path: pathlib.Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(workflow: dict[str, Any]) -> Any:
    # PyYAML (YAML 1.1) reads the bare key `on` as the boolean True.
    return workflow.get("on", workflow.get(True))


def _step(job: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [step for step in job["steps"] if step.get("name") == name]
    assert len(matches) == 1, f"expected one step named {name!r}, found {len(matches)}"
    return matches[0]


def _matrix(job: dict[str, Any]) -> list[dict[str, str]]:
    return job["strategy"]["matrix"]["include"]


@pytest.fixture(scope="module")
def preview() -> dict[str, Any]:
    return _load(_PREVIEW)


def test_manual_trigger_only(preview: dict[str, Any]) -> None:
    triggers = _triggers(preview)
    assert isinstance(triggers, dict) and set(triggers) == {"workflow_dispatch"}
    assert not triggers["workflow_dispatch"], "no dispatch input: the run builds the chosen ref"


def test_least_privilege_and_no_release_environment(preview: dict[str, Any]) -> None:
    assert preview["permissions"] == {"contents": "read"}
    for name, job in preview["jobs"].items():
        assert "environment" not in job, (
            f"{name}: a deployment environment (pypi) is a release path"
        )
        for scope, level in (job.get("permissions") or {}).items():
            assert _ALLOWED_JOB_PERMISSIONS.get(scope) == level, f"{name}: {scope}: {level}"
    writers = [
        name for name, job in preview["jobs"].items() if "packages" in job.get("permissions", {})
    ]
    assert writers == ["images"]


def test_no_release_path_in_text() -> None:
    text = _PREVIEW.read_text(encoding="utf-8").lower()
    # The header documents what the workflow never does; only the executable part is scanned.
    body = text.split("\nname: preview-images\n", 1)[1]
    for needle in _FORBIDDEN_TEXT:
        assert needle not in body, f"preview-images.yml mentions {needle!r} outside its header"
    assert not re.search(r":latest|latest-(cpu|gpu)", body)


def test_images_run_after_the_gate(preview: dict[str, Any]) -> None:
    jobs = preview["jobs"]
    assert set(jobs) == {"gate", "images"}
    assert jobs["gate"] == {"uses": "./.github/workflows/gate.yml"}
    assert jobs["images"]["needs"] == "gate"


def test_only_preview_tags_are_pushed(preview: dict[str, Any]) -> None:
    job = preview["jobs"]["images"]
    derive = _step(job, "Derive the preview tag from the commit")
    assert _PREVIEW_TAG_LINE in derive["run"]
    assert derive["env"] == {"COMMIT_SHA": "${{ github.sha }}", "SUFFIX": "${{ matrix.suffix }}"}

    meta = _step(job, "Compute image tags + labels")["with"]
    assert meta["flavor"].splitlines() == ["latest=false"]
    assert meta["tags"].splitlines() == ["type=raw,value=${{ env.PREVIEW_TAG }}"]

    build = _step(job, "Build + push")["with"]
    assert build["tags"] == "${{ steps.meta.outputs.tags }}", "the push must use the checked tags"

    names = [step.get("name") for step in job["steps"]]
    assert names.index("Assert preview-only tags") < names.index("Build + push")
    guard = _step(job, "Assert preview-only tags")["run"]
    assert 'expected="ghcr.io/${owner_lc}/docforge-${IMAGE_NAME}:${PREVIEW_TAG}"' in guard
    assert "exit 1" in guard


def test_matrix_mirrors_the_release_images(preview: dict[str, Any]) -> None:
    legs = _matrix(preview["jobs"]["images"])
    assert {(leg["name"], leg["suffix"]) for leg in legs} == _PREVIEW_IMAGES
    assert len(legs) == len(_PREVIEW_IMAGES)
    release = {
        (leg["name"], leg["suffix"]): leg for leg in _matrix(_load(_RELEASE)["jobs"]["images"])
    }
    for leg in legs:
        assert leg == release[(leg["name"], leg["suffix"])], f"{leg['name']}{leg['suffix']} drifted"


@pytest.mark.parametrize("workflow", sorted(_WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_actions_are_pinned_by_sha(workflow: pathlib.Path) -> None:
    unpinned = []
    for job in _load(workflow)["jobs"].values():
        refs = [job.get("uses")] + [step.get("uses") for step in job.get("steps", [])]
        for ref in filter(None, refs):
            if not ref.startswith("./") and not _PINNED_ACTION.match(ref):
                unpinned.append(ref)
    assert not unpinned, f"{workflow.name}: actions not pinned by commit SHA: {unpinned}"
