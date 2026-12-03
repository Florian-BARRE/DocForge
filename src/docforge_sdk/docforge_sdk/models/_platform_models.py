# ====== Code Summary ======
# The platform half of the ``docforge_sdk.models`` public surface: the shared vocabulary and the models of
# the service-wide resources (auth, audit, health, capabilities, jobs, blobs, transfers, trace, index
# rebuild). The package facade star-imports this module and adds its ``__all__`` to its own, so every name
# listed here is importable from ``docforge_sdk.models``; a name left out of ``__all__`` is not exported.

# ====== Local Project Imports ======
# ------------------- Shared vocabulary ------------------- #
from ._shared import (
    Capability,
    DocumentStatus,
    EnrichmentKind,
    EnrichmentStatus,
    FieldOrigin,
    FieldScope,
    FieldType,
    KeyPermissions,
    KeyProfile,
    SourceKind,
)

# ------------------- Audit models ------------------- #
from .audit import AuditEntry, AuditPage

# ------------------- Auth models ------------------- #
from .auth import CreatedKey, CreateKeyRequest, KeyInfo, RotateKeyRequest, WhoAmI

# ------------------- Blobs models ------------------- #
from .blobs import BlobContent

# ------------------- Capabilities models ------------------- #
from .capabilities import CapabilitiesResponse, CapabilityMatrix, ServiceInfo

# ------------------- Health models ------------------- #
from .health import (
    CollectionHealthResponse,
    CollectionHealthSummary,
    CollectionListVerdict,
    HealthStatus,
    HealthVerdict,
    IngestHealth,
    ProbeStatus,
    ProviderProbeResult,
    SearchHealth,
    SearchIndex,
)

# ------------------- Index rebuild models ------------------- #
from .index_rebuild import RebuildIndexAccepted

# ------------------- Jobs models ------------------- #
from .jobs import (
    CancelResult,
    CollectionCost,
    CollectionFailureBucket,
    FailureBreakdown,
    FailureBucket,
    JobEvent,
    JobEventPayload,
    JobPage,
    JobStatus,
    JobTimeseries,
    JobTrace,
    NewFailures,
    QueueDepth,
    StageDurations,
    TimeseriesBucket,
    WorkerActivity,
    WorkersLive,
)

# ------------------- Trace payloads models ------------------- #
from .trace import TracePurgeResult

# ------------------- Transfers models ------------------- #
from .transfers import TransferAccepted, TransferStatus

# ------------------- Public API ------------------- #
__all__ = [
    "Capability",
    "KeyPermissions",
    "KeyProfile",
    "FieldType",
    "FieldOrigin",
    "FieldScope",
    "SourceKind",
    "DocumentStatus",
    "EnrichmentKind",
    "EnrichmentStatus",
    "AuditEntry",
    "AuditPage",
    "CreateKeyRequest",
    "RotateKeyRequest",
    "CreatedKey",
    "KeyInfo",
    "HealthStatus",
    "ProbeStatus",
    "ProviderProbeResult",
    "HealthVerdict",
    "IngestHealth",
    "SearchIndex",
    "SearchHealth",
    "CollectionHealthResponse",
    "CollectionListVerdict",
    "CollectionHealthSummary",
    "JobStatus",
    "JobPage",
    "JobEvent",
    "JobEventPayload",
    "JobTrace",
    "WorkerActivity",
    "WorkersLive",
    "CancelResult",
    "FailureBucket",
    "CollectionFailureBucket",
    "FailureBreakdown",
    "TimeseriesBucket",
    "JobTimeseries",
    "NewFailures",
    "BlobContent",
    "CapabilitiesResponse",
    "CapabilityMatrix",
    "ServiceInfo",
    "QueueDepth",
    "StageDurations",
    "CollectionCost",
    "WhoAmI",
    "TransferAccepted",
    "TransferStatus",
    "TracePurgeResult",
    "RebuildIndexAccepted",
]
