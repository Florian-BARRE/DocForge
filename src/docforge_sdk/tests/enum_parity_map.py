# ====== Code Summary ======
# Shared source of truth for the enum-VALUE parity check: the mapping from each OpenAPI enum schema
# name to the SDK enum that mirrors it, and the checker that compares their values. The field parity
# (parity_map.py) only compares property names and required sets, so a value the server adds to an
# enum it serves (DocumentStatus "cancelled", ProbeStatus "blocked") slipped through and broke every
# SDK parsing it. Imported by the offline pytest guard (against the committed snapshot) and by
# check_schema_drift.py (against the freshly-dumped API, the `sdk-parity` CI job); the inline property
# enums are checked through tests/inline_enum_parity.py. A helper module,
# not a test module — pytest does not collect it.

# ====== Standard Library Imports ======
from enum import StrEnum
from typing import Any

# ====== Local Project Imports ======
from docforge_sdk.models._shared import (
    Capability,
    DocumentStatus,
    EnrichmentKind,
    EnrichmentStatus,
    FieldOrigin,
    FieldScope,
    FieldType,
    KeyProfile,
    SourceKind,
)
from docforge_sdk.models.health import (
    CollectionListVerdict,
    HealthVerdict,
    ProbeOutcome,
    ProbeStatus,
)
from tests.inline_enum_parity import InlineEnumParityChecker
from tests.parity_pipeline_blobs import PIPELINE_BLOB_SCHEMAS

# The SDK-only member a tolerant enum parses unknown values into; the server never sends it.
_TOLERANT_FALLBACK = "unknown"

# Every enum schema the SDK mirrors, keyed by its OpenAPI component-schema name.
ENUMS: dict[str, type[StrEnum]] = {
    "Capability": Capability,
    "KeyProfile": KeyProfile,
    "FieldType": FieldType,
    "FieldOrigin": FieldOrigin,
    "FieldScope": FieldScope,
    "SourceKind": SourceKind,
    "DocumentStatus": DocumentStatus,
    "EnrichmentKind": EnrichmentKind,
    "EnrichmentStatus": EnrichmentStatus,
    "ProbeStatus": ProbeStatus,
    "HealthVerdict": HealthVerdict,
    "CollectionListVerdict": CollectionListVerdict,
    "ProbeOutcome": ProbeOutcome,
}


class EnumParityChecker:
    """Compares the enum values an OpenAPI document declares with the SDK enums that mirror them."""

    def problems(self, schemas: dict[str, Any]) -> list[str]:
        """
        List every enum schema whose values the SDK does not mirror exactly.

        Args:
            schemas (dict[str, Any]): The ``components.schemas`` mapping of an OpenAPI document.

        Returns:
            list[str]: One line per untracked enum schema or value mismatch; empty when they agree.
        """
        problems: list[str] = []
        for name, schema in sorted(schemas.items()):
            # 1. Only string enums the SDK types; the opaque pipeline-blob enums stay untyped by design.
            if "enum" not in schema or name in PIPELINE_BLOB_SCHEMAS:
                continue
            if name not in ENUMS:
                problems.append(
                    f"untracked enum schema: {name} (add it to tests/enum_parity_map.py)"
                )
                continue

            # 2. The SDK must know every served value (else it fails to parse a response) and no
            #    value the server dropped (else it sends one the API rejects); UNKNOWN is SDK-only.
            api_values = {str(value) for value in schema["enum"]}
            sdk_values = {member.value for member in ENUMS[name]} - {_TOLERANT_FALLBACK}
            if api_values != sdk_values:
                problems.append(
                    f"{name}: enum values differ (missing in SDK={sorted(api_values - sdk_values)}, "
                    f"unknown to API={sorted(sdk_values - api_values)})"
                )

        # 3. A mirrored enum the API no longer declares was renamed or removed.
        problems.extend(
            f"{name}: missing from the API's enum schemas (renamed or removed?)"
            for name in sorted(set(ENUMS) - set(schemas))
        )

        # 4. The enums declared inline in a mirrored schema's properties (tests/inline_enum_parity.py).
        problems.extend(InlineEnumParityChecker().problems(schemas))
        return problems


__all__ = ["ENUMS", "EnumParityChecker"]
