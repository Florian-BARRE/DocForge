# ====== Code Summary ======
# What a git worktree gets at creation (`setup`: the local env files of the main checkout; nothing
# installed, nothing started) and loses at removal (`stop`: the compose stack it recorded).
# Whoever starts a stack records its compose project name, one line, in .worktree/compose.
# The stack is stopped without `-v`: the dev scenarios share the project name `docforge`, so its
# volumes may hold the data of another checkout.
# `stop` exits 1 and says why when a recorded stack could not be stopped.

# ====== Standard Library Imports ======
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Final

# ====== Constants ======
ENV_FILES: Final[tuple[str, ...]] = (".env", "services/docforge/.env")
_COMPOSE_FILE: Final[str] = "compose/compose.dev-cpu.yml"
_STATE: Final[str] = ".worktree"
_TIMEOUT_SECONDS: Final[int] = 120


class Worktree:
    """One worktree of the project.

    Args:
        root (Path): The worktree.
        main (Path | None): The main checkout, None when unknown.
    """

    def __init__(self, *, root: Path, main: Path | None) -> None:
        self._root = root
        self._main = main
        self._state = root / _STATE

    # =======================
    #   Private Methods
    # =======================
    def _down(self, project: str) -> None:
        docker = shutil.which("docker")
        if docker is None:
            raise OSError("docker is not installed")
        subprocess.run(
            [docker, "compose", "-f", _COMPOSE_FILE, "-p", project]
            + ["--profile", "full", "down", "--remove-orphans"],
            cwd=self._root,
            check=True,
            timeout=_TIMEOUT_SECONDS,
        )

    # =======================
    #   Public Methods
    # =======================
    def setup(self) -> list[str]:
        """Copy the missing env files from the main checkout; returns those copied."""
        self._state.mkdir(exist_ok=True)
        # The folder ignores itself: it never makes the worktree look uncommitted.
        (self._state / ".gitignore").write_text("*\n", encoding="utf-8")
        copied: list[str] = []
        for name in ENV_FILES:
            target = self._root / name
            source = self._main / name if self._main else None
            if source and source.is_file() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                copied.append(name)
        return copied

    def stop(self) -> str | None:
        """Stop the recorded compose stack; returns its project name, None when none is recorded.

        Raises:
            OSError: Docker is not installed, or the record cannot be read.
            subprocess.SubprocessError: `docker compose down` failed or timed out.
        """
        record = self._state / "compose"
        if not record.is_file():
            return None
        # utf-8-sig: a record written by Windows PowerShell starts with a byte order mark.
        project = record.read_text(encoding="utf-8-sig").strip()
        if project:
            self._down(project)
        record.unlink()
        return project or None


def main(argv: list[str] | None = None) -> int:
    """The entry point: the one place that reads the environment."""
    parser = argparse.ArgumentParser(description="The worktree's preparation and cleanup.")
    parser.add_argument("action", choices=("setup", "stop"))
    action = parser.parse_args(argv).action
    main_checkout = os.environ.get("ORCA_ROOT_PATH", "")
    worktree = Worktree(
        root=Path(__file__).resolve().parents[1],
        main=Path(main_checkout) if main_checkout else None,
    )
    if action == "setup":
        copied = worktree.setup()
        sys.stdout.write(f"env files copied: {', '.join(copied) or 'none'}\n")
        return 0
    try:
        project = worktree.stop()
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        sys.stderr.write(f"not stopped, compose stack: {error}\n")
        return 1
    if project:
        sys.stdout.write(f"stopped the compose stack {project} (volumes kept)\n")
    else:
        sys.stdout.write("nothing to stop: this worktree recorded no compose stack\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
