# ====== Code Summary ======
# services/db/trace — the pure execution-tree code lives there, and ONLY there: the old
# ``postgresql.apis`` compatibility re-exports are retired, so a second import path cannot creep back.

import importlib

import pytest

from shared_libs.services.db import trace
from shared_libs.services.db.postgresql import apis


def test_trace_package_exposes_the_pure_trace_classes():
    assert {"ExecutionTreeFlattener", "FlatNode", "TraceRefs"} <= set(trace.__all__)
    assert trace.ExecutionTreeFlattener.__module__.startswith("shared_libs.services.db.trace.")
    assert trace.TraceRefs.__module__.startswith("shared_libs.services.db.trace.")


def test_the_apis_package_no_longer_reexports_the_trace_classes():
    assert not {"ExecutionTreeFlattener", "FlatNode", "TraceRefs"} & set(apis.__all__)
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("shared_libs.services.db.postgresql.apis.execution_tree")
