# ====== Code Summary ======
# The worktree hooks of orca.yaml (scripts/worktree.py): setup copies only the local env files and
# never overwrites one; stop touches only the compose stack the worktree recorded, keeps its volumes
# and fails loudly when it cannot stop it. Docker is never called.

# ====== Standard Library Imports ======
import importlib.util
import pathlib
import types

# ====== Third-Party Library Imports ======
import pytest

_SCRIPT = pathlib.Path(__file__).resolve().parents[5] / "scripts" / "worktree.py"


def _load() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("worktree_hooks", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _record(root: pathlib.Path, content: str) -> pathlib.Path:
    record = root / ".worktree" / "compose"
    record.parent.mkdir()
    record.write_text(content, encoding="utf-8")
    return record


def test_setup_copies_the_env_files_and_never_overwrites_one(tmp_path: pathlib.Path) -> None:
    hooks = _load()
    main, root = tmp_path / "main", tmp_path / "worktree"
    (main / "services" / "docforge").mkdir(parents=True)
    root.mkdir()
    (main / ".env").write_text("FROM=main\n", encoding="utf-8")
    (main / "services" / "docforge" / ".env").write_text("A=1\n", encoding="utf-8")
    (main / "other.env").write_text("B=2\n", encoding="utf-8")
    (root / ".env").write_text("FROM=worktree\n", encoding="utf-8")

    copied = hooks.Worktree(root=root, main=main).setup()

    assert copied == ["services/docforge/.env"]
    assert (root / ".env").read_text(encoding="utf-8") == "FROM=worktree\n"
    assert not (root / "other.env").exists()


def test_stop_does_nothing_without_a_record(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooks = _load()
    monkeypatch.setattr(hooks.subprocess, "run", lambda *a, **k: pytest.fail("docker was called"))

    assert hooks.Worktree(root=tmp_path, main=None).stop() is None


def test_stop_downs_the_recorded_stack_and_keeps_its_volumes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooks = _load()
    record = _record(tmp_path, "﻿docforge\n")
    calls: list[list[str]] = []
    monkeypatch.setattr(hooks.shutil, "which", lambda name: name)
    monkeypatch.setattr(hooks.subprocess, "run", lambda command, **k: calls.append(command))

    assert hooks.Worktree(root=tmp_path, main=None).stop() == "docforge"
    assert calls[0][calls[0].index("-p") + 1] == "docforge"
    assert "down" in calls[0] and "-v" not in calls[0] and "--volumes" not in calls[0]
    assert not record.exists()


def test_stop_keeps_the_record_and_fails_without_docker(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooks = _load()
    record = _record(tmp_path, "docforge\n")
    monkeypatch.setattr(hooks.shutil, "which", lambda name: None)

    with pytest.raises(OSError, match="docker is not installed"):
        hooks.Worktree(root=tmp_path, main=None).stop()
    assert record.exists()
