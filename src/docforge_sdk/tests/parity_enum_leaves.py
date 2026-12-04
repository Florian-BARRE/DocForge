# ====== Code Summary ======
# The SDK enums the parity checks deliberately do NOT diff as models: each is a pure StrEnum, not a
# BaseModel, so it has no model_json_schema() of its own; its values are exercised through the tracked
# model field that carries it (and its value set through tests/enum_parity_map.py). Split out of
# parity_map.py (which merges them into its SKIPPED table) to keep that module within the file-size
# limit. A helper module, not a test module — pytest does not collect it.

# SDK enum name -> why it is skipped (the tracked field that exercises its values).
ENUM_LEAF_REASONS: dict[str, str] = {
    "ProbeStatus": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values "
    "are exercised indirectly via ProviderProbeResult.status.",
    "HealthVerdict": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values "
    "are exercised indirectly via CollectionHealthResponse.verdict.",
    "CollectionListVerdict": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its "
    "values are exercised indirectly via CollectionHealthSummary.verdict.",
    "ProbeOutcome": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values "
    "are exercised indirectly via RecordedProbe.outcome.",
    "Capability": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values are "
    "exercised indirectly via KeyPermissions.capabilities.",
    "KeyProfile": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values are "
    "exercised indirectly via KeyPermissions.profile / WhoAmI.profile.",
    "FieldType": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values are "
    "exercised indirectly via FieldSpecModel.field_type.",
    "FieldOrigin": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values are "
    "exercised indirectly via FieldSpecModel.origin.",
    "FieldScope": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values are "
    "exercised indirectly via FieldSpecModel.scope.",
    "SourceKind": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values are "
    "exercised indirectly via DocumentDetail.source_kind.",
    "DocumentStatus": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values "
    "are exercised indirectly via DocumentFilter.status / DocumentListItem.status.",
    "EnrichmentKind": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values "
    "are exercised indirectly via IREnrichment.kind.",
    "EnrichmentStatus": "pure StrEnum, not a BaseModel — no model_json_schema() of its own; its values "
    "are exercised indirectly via IREnrichment.status.",
}

__all__ = ["ENUM_LEAF_REASONS"]
