# ====== Code Summary ======
# The enum-VALUE parity of the INLINE enums: a property of a mirrored schema that declares its own
# `enum` (directly, inside `anyOf`, or as array items) instead of referencing an enum component. The
# SDK mirrors most of them as `Literal[...]` on the model field (`trace_verbosity`, `ConfigDiffEntry.op`)
# and fails to parse a response the same way when the server adds a value. Compared for every pair of
# tests/parity_map.MODELS; a property the SDK types as plain `str` is untyped and skipped. Shared by
# the offline guard and check_schema_drift.py. A helper module — pytest does not collect it.

# ====== Standard Library Imports ======
import types
from enum import Enum
from typing import Annotated, Any, Literal, Union, get_args, get_origin

# ====== Third-Party Library Imports ======
from pydantic import BaseModel

# ====== Local Project Imports ======
from tests.parity_map import MODELS

# The SDK-only member a tolerant enum parses unknown values into; the server never sends it.
_TOLERANT_FALLBACK = "unknown"


class InlineEnumParityChecker:
    """Compares each inline property enum of the API with the values the SDK field accepts."""

    def problems(self, schemas: dict[str, Any]) -> list[str]:
        """
        List every mirrored property whose inline enum values differ from the SDK field's.

        Args:
            schemas (dict[str, Any]): The ``components.schemas`` mapping of an OpenAPI document.

        Returns:
            list[str]: One line per mismatch; empty when every typed property agrees.
        """
        problems: list[str] = []
        for name, model in MODELS.items():
            if name not in schemas:
                continue  # reported by the field-parity diff (renamed or removed schema)
            problems.extend(self._model_problems(name, model, schemas[name]))
        return problems

    def _model_problems(
        self, name: str, model: type[BaseModel], schema: dict[str, Any]
    ) -> list[str]:
        """Compare the inline enums of one schema with the fields of the SDK model mirroring it."""
        problems: list[str] = []
        fields = {field.alias or key: field for key, field in model.model_fields.items()}
        for prop, prop_schema in schema.get("properties", {}).items():
            # 1. Only a property declaring its own enum, mirrored by a field the SDK types.
            api_values = self._inline_values(prop_schema)
            if api_values is None or prop not in fields:
                continue
            sdk_values = self._annotation_values(fields[prop].annotation)
            if sdk_values is None:
                continue  # typed as plain str: untyped, nothing to drift

            # 2. The served values and the SDK's accepted ones must be the same set.
            if api_values != sdk_values:
                problems.append(
                    f"{name}.{prop}: inline enum values differ (missing in SDK="
                    f"{sorted(api_values - sdk_values)}, unknown to API="
                    f"{sorted(sdk_values - api_values)})"
                )
        return problems

    @staticmethod
    def _inline_values(prop_schema: dict[str, Any]) -> set[str] | None:
        """The inline enum values of a property (direct, in `anyOf`/`oneOf`, or array items)."""
        candidates = [prop_schema, *prop_schema.get("anyOf", []), *prop_schema.get("oneOf", [])]
        values: set[str] = set()
        for candidate in candidates:
            values.update(str(v) for v in candidate.get("enum", []))
            values.update(str(v) for v in candidate.get("items", {}).get("enum", []))
        return values or None

    def _annotation_values(self, annotation: Any) -> set[str] | None:
        """
        The values a field annotation accepts, through Optional, unions, lists and Annotated.

        Returns:
            set[str] | None: The Literal / enum values; None when nothing constrains the values.
        """
        origin = get_origin(annotation)
        if origin is Literal:
            return {str(arg) for arg in get_args(annotation)}
        if isinstance(annotation, type) and issubclass(annotation, Enum):
            return {str(member.value) for member in annotation} - {_TOLERANT_FALLBACK}
        if origin is Annotated:
            return self._annotation_values(get_args(annotation)[0])
        if origin in (Union, types.UnionType) and str in get_args(annotation):
            return None  # a free-text alternative accepts any value
        if origin in (Union, types.UnionType, list, set, frozenset, tuple):
            found = [self._annotation_values(arg) for arg in get_args(annotation)]
            constrained = [values for values in found if values is not None]
            return set().union(*constrained) if constrained else None
        return None


__all__ = ["InlineEnumParityChecker"]
