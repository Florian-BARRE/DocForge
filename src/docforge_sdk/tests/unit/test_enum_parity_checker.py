# ====== Code Summary ======
# The enum-value parity checker reports a value the API adds to an enum the SDK mirrors — a component
# enum (DocumentStatus) or an inline property enum (trace_verbosity, ConfigDiffEntry.op, an Optional
# Literal) — and stays quiet on the committed snapshot and on a property the SDK types as plain str.

# ====== Standard Library Imports ======
import copy
import json
from pathlib import Path
from typing import Any

# ====== Third-Party Library Imports ======
import pytest

# ====== Local Project Imports ======
from tests.enum_parity_map import EnumParityChecker

_SNAPSHOT = Path(__file__).resolve().parents[1] / "openapi_snapshot.json"


def _schemas() -> dict[str, Any]:
    schemas: dict[str, Any] = json.loads(_SNAPSHOT.read_text(encoding="utf-8"))["components"][
        "schemas"
    ]
    return copy.deepcopy(schemas)


def _add_inline_value(prop_schema: dict[str, Any], value: str) -> None:
    """Add a value to a property's inline enum, wherever it sits (direct or inside anyOf)."""
    for candidate in [prop_schema, *prop_schema.get("anyOf", [])]:
        if "enum" in candidate:
            candidate["enum"].append(value)
            return
    raise AssertionError("no inline enum on this property")


def test_the_committed_snapshot_has_no_enum_drift() -> None:
    assert EnumParityChecker().problems(_schemas()) == []


def test_a_value_added_to_a_component_enum_is_reported() -> None:
    schemas = _schemas()
    schemas["DocumentStatus"]["enum"].append("archived")
    problems = EnumParityChecker().problems(schemas)
    assert any("DocumentStatus" in p and "archived" in p for p in problems), problems


@pytest.mark.parametrize(
    ("schema", "prop"),
    [
        ("CollectionModel", "trace_verbosity"),
        ("CollectionListItem", "trace_verbosity"),
        ("UpdateCollectionResponse", "trace_verbosity"),
        ("ConfigDiffEntry", "op"),
        ("CreateCollectionRequest", "preset"),  # Optional[Literal[...]] — the value sits in anyOf
    ],
)
def test_a_value_added_to_an_inline_enum_is_reported(schema: str, prop: str) -> None:
    schemas = _schemas()
    _add_inline_value(schemas[schema]["properties"][prop], "a_new_value")
    problems = EnumParityChecker().problems(schemas)
    assert any(f"{schema}.{prop}" in p and "a_new_value" in p for p in problems), problems


def test_a_property_the_sdk_types_as_str_is_untyped() -> None:
    # PreviewJobResult.status is a plain str in the SDK: any value parses, nothing to drift.
    schemas = _schemas()
    _add_inline_value(schemas["PreviewJobResult"]["properties"]["status"], "a_new_value")
    assert EnumParityChecker().problems(schemas) == []
