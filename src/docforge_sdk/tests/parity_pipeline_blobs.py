# ====== Code Summary ======
# The OpenAPI schemas the SDK deliberately does NOT mirror because they live inside the pipeline
# engine's opaque graph JSON, with the one reason shared by all of them. Split out of parity_map.py
# (which merges them into its SKIPPED table) to keep that module within the file-size limit. A helper
# module, not a test module — pytest does not collect it.

# Every schema nested inside the pipeline engine's OPAQUE graph JSON (the blob / palette / issues /
# explored / stages payloads). Per docforge_sdk/models/pipelines.py's module docstring, this is a
# DELIBERATE design choice, not a coverage gap: "The graph JSON is OPAQUE to the SDK: every payload the
# engine owns ... is typed as dict/list[dict]; only the stable ENVELOPE fields carry precise types."
# The matching request-body schemas (InspectRequest/EditRequest/StageViewRequest/StageApplyRequest) are
# built and sent as raw dicts too (see resources/pipelines.py: `json={"blob": blob}` etc.), so they are
# exempt for the identical reason — there is no pydantic request model to mirror them against.
OPAQUE_PIPELINE_BLOB_REASON = (
    "opaque pipeline-graph JSON (by design, not an oversight) — the SDK deliberately keeps the "
    "engine-owned blob/palette/issues/explored/stages payload untyped (dict/list[dict]); only the "
    "response ENVELOPE is mirrored. See the module docstring of docforge_sdk/models/pipelines.py and "
    "the request-spec builders in docforge_sdk/resources/pipelines.py."
)

# Transitions, bindings, node blobs, edit operations, palette/introspection and stage view/apply —
# every nested member of the opaque pipeline blob (see OPAQUE_PIPELINE_BLOB_REASON above).
PIPELINE_BLOB_SCHEMAS: list[str] = [
    # Transitions (control edges).
    "Transition",
    "Always",
    "OnSuccess",
    "OnFailure",
    "ScoreBelow",
    "WhenEquals",
    "Condition",
    # Bindings (data edges).
    "Binding",
    "FromRunInput",
    "FromNode",
    "FromGroupInput",
    "FromFirst",
    # Node blob variants (the graph's own node JSON).
    "NodeBlob-Input",
    "NodeBlob-Output",
    "GroupNodeBlob-Input",
    "GroupNodeBlob-Output",
    "ForEachNodeBlob-Input",
    "ForEachNodeBlob-Output",
    "ActionNodeBlob",
    # Edit operations (server-side graph mutation) + their request envelope.
    "AddNode",
    "AddLoop",
    "RemoveNode",
    "SetAfter",
    "SetBinding",
    "SetChain",
    "SetCondition",
    "SetConfig",
    "SetLoopProp",
    "SetProvider",
    "SetStack",
    "SetStageConfig",
    "InsertFragment",
    "DisableStage",
    "EnableStage",
    "EditOperation",
    "EditRequest",
    "InspectRequest",
    # Palette / introspection (describes the graph and its available blocks).
    "ExploredNode",
    "NodeDescription",
    "NodeType",
    "IoSlot",
    "FamilyCatalog",
    "FamilyMode",
    "Palette",
    "ErrorPolicy",
    "MechanicCard",
    "MechanicsDescription",
    "ArtefactCard",
    "ChainSpec",
    "ChainStep",
    "ChainView",
    "StackMethod",
    # Stage view / apply (the stackable-stage editing surface).
    "StageAction",
    "StageApplyRequest",
    "CollectionStageApplyRequest",
    "StageKind",
    "StageView",
    "ProviderSlotView",
    "StageViewRequest",
    # Validation issues surfaced inside the opaque `issues: list[dict]` field.
    "ValidationCode",
    "ValidationIssue",
]


__all__ = ["OPAQUE_PIPELINE_BLOB_REASON", "PIPELINE_BLOB_SCHEMAS"]
