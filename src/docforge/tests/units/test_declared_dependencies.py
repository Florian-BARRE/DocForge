# ====== Code Summary ======
# A package the runtime code imports by name must be a declared dependency of src/docforge, not a
# transitive one that happens to be in the lock: a move of the package that brings it would then fail
# at the import of a worker module instead of at lock time. Only the imports listed here are checked
# (the ones a past change relied on without declaring); add a line when a module starts importing
# another transitive package by name.

# ====== Standard Library Imports ======
import ast
import re
import tomllib
from pathlib import Path

# ====== Third-Party Imports ======
import pytest

_PROJECT = Path(__file__).resolve().parents[2]

# (module that imports it, imported top-level name, distribution that must be declared)
_DECLARED_IMPORTS = [
    ("shared/libs/pipelines/nodes/openai_compat/client_pool.py", "httpx2", "httpx2"),
]


def _declared_distributions() -> set[str]:
    """The normalised names of the runtime dependencies of src/docforge's pyproject.toml."""
    project = tomllib.loads((_PROJECT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return {
        re.split(r"[<>=!~\[;\s]", requirement, maxsplit=1)[0].lower().replace("_", "-")
        for requirement in project["dependencies"]
    }


def _imported_top_level_names(module: Path) -> set[str]:
    """The top-level names a module imports absolutely (``import x.y`` and ``from x import y``)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


@pytest.mark.parametrize(("module", "imported", "distribution"), _DECLARED_IMPORTS)
def test_a_package_imported_by_name_is_declared(module, imported, distribution) -> None:
    """The import is still there (so the entry stays meaningful) and its distribution is declared."""
    assert imported in _imported_top_level_names(_PROJECT / module), (
        f"{module} no longer imports {imported}: drop its line from _DECLARED_IMPORTS"
    )
    assert distribution in _declared_distributions(), (
        f"{module} imports {imported}: declare {distribution} in src/docforge/pyproject.toml"
    )
