# ====== Code Summary ======
# The collection half of the ``docforge_sdk.models`` public surface: the models of a collection and what
# it holds (contract and schema operations, documents, corpus grid, explorer, IR, search, pipelines,
# preview, estimate, storage, snippets, aliases, config history). The package facade star-imports this
# module and adds its ``__all__`` to its own, so every name listed here is importable from
# ``docforge_sdk.models``; a name left out of ``__all__`` is not exported.

# ====== Local Project Imports ======
# ------------------- Collection alias models ------------------- #
from .collection_aliases import (
    CollectionAliasModel,
    SetCollectionAliasRequest,
    SetCollectionAliasResponse,
)

# ------------------- Collections models ------------------- #
from .collections import (
    BulkReingestAccepted,
    BulkReingestRequest,
    CollectionContractSchemaResponse,
    CollectionDescription,
    CollectionListItem,
    CollectionModel,
    CreateCollectionRequest,
    FieldGuide,
    FieldSpec,
    ReingestJobHandle,
    SearchTargetGuide,
    UpdateCollectionRequest,
    UpdateCollectionResponse,
)

# ------------------- Config history models ------------------- #
from .config_versions import (
    ConfigDiffEntry,
    ConfigVersionDetail,
    ConfigVersionDiffResponse,
    ConfigVersionListResponse,
    ConfigVersionRestoreResponse,
    ConfigVersionSummary,
)

# ------------------- Corpus filter + grid models ------------------- #
from .corpus import (
    BulkDeleteResponse,
    BulkEnabledResponse,
    BulkReingestResponse,
    DateRange,
    DocumentFilter,
    DocumentGridRow,
    DocumentQueryRequest,
    DocumentQueryResponse,
    DocumentSelector,
    DocumentSort,
    MetadataFilter,
    NumberRange,
    Pagination,
    TextFilter,
)

# ------------------- Documents models ------------------- #
from .documents import (
    DocumentEnabledResponse,
    DocumentView,
    EnabledPatch,
    MetadataUpdateResponse,
    MetadataValuesPatch,
    UploadAccepted,
)

# ------------------- Estimate models ------------------- #
from .estimate import (
    AssumptionOverrides,
    CollectionEstimateRequest,
    CostEstimate,
    EstimateAssumptions,
    EstimateOverrides,
    ModelRateOverride,
    RateOverrides,
    StageEstimate,
    VolumeEstimate,
)

# ------------------- Explorer models ------------------- #
from .explorer import (
    BulkChunkEnabledPatch,
    BulkChunkEnabledResponse,
    ChunkContext,
    ChunkEnabledPatch,
    ChunkEnabledResult,
    ChunkInfo,
    ChunkPage,
    ContextChunk,
    DocumentDetail,
    DocumentListItem,
    DocumentOutline,
    MetadataValue,
    OutlineHeading,
    PageInfo,
)

# ------------------- IR models ------------------- #
from .ir import (
    DocumentIRModel,
    DocumentProvenance,
    IRBlock,
    IREnrichment,
    IRFigure,
    IRTable,
)

# ------------------- Pipelines models ------------------- #
from .pipelines import (
    CollectionStageApplyResponse,
    EditResponse,
    InspectResponse,
    PipelineDesignResponse,
    PipelineIndexResponse,
    PipelinePreset,
    PipelineSurface,
    StageApplyResponse,
    StageViewResponse,
)

# ------------------- Preview models ------------------- #
from .preview import (
    PreviewChunk,
    PreviewCost,
    PreviewIrSummary,
    PreviewJobAccepted,
    PreviewJobResult,
    PreviewResponse,
    PreviewTraceNode,
    PreviewWait,
)

# ------------------- Collection schema ops ------------------- #
from .schema_ops import (
    AddFieldOp,
    FieldOp,
    FieldPatch,
    RemoveFieldOp,
    RenameFieldOp,
    SchemaDiff,
    SchemaDiffModifiedField,
    SchemaDiffRename,
    UpdateFieldOp,
)

# ------------------- Search models ------------------- #
from .search import (
    BlockLocation,
    ChunkBrowseRequest,
    ChunkBrowseResponse,
    SearchHealthSummary,
    SearchHint,
    SearchHit,
    SearchRequest,
    SearchResponse,
    SearchTarget,
)

# ------------------- Snippet models ------------------- #
from .snippets import (
    SNIPPET_FILE_EXTENSION,
    CollectionSnippet,
    SnippetImportResult,
    SnippetKind,
)

# ------------------- Storage models ------------------- #
from .storage import (
    CollectionStorageResponse,
    DocumentStorageModel,
    PostgresFootprintModel,
    QdrantFootprintModel,
    S3FootprintModel,
)

# ------------------- Public API ------------------- #
__all__ = [
    "FieldSpec",
    "CollectionModel",
    "CollectionListItem",
    "CreateCollectionRequest",
    "UpdateCollectionRequest",
    "UpdateCollectionResponse",
    "FieldPatch",
    "AddFieldOp",
    "UpdateFieldOp",
    "RemoveFieldOp",
    "RenameFieldOp",
    "FieldOp",
    "SchemaDiff",
    "SchemaDiffModifiedField",
    "SchemaDiffRename",
    "BulkReingestRequest",
    "ReingestJobHandle",
    "BulkReingestAccepted",
    "UploadAccepted",
    "EnabledPatch",
    "DocumentEnabledResponse",
    "MetadataValuesPatch",
    "MetadataUpdateResponse",
    "DocumentView",
    "ConfigDiffEntry",
    "CollectionAliasModel",
    "SetCollectionAliasRequest",
    "SetCollectionAliasResponse",
    "ConfigVersionDetail",
    "ConfigVersionDiffResponse",
    "ConfigVersionListResponse",
    "ConfigVersionRestoreResponse",
    "ConfigVersionSummary",
    "SNIPPET_FILE_EXTENSION",
    "SnippetKind",
    "CollectionSnippet",
    "SnippetImportResult",
    "DateRange",
    "DocumentFilter",
    "MetadataFilter",
    "NumberRange",
    "TextFilter",
    "CollectionEstimateRequest",
    "EstimateAssumptions",
    "StageEstimate",
    "VolumeEstimate",
    "CostEstimate",
    "EstimateOverrides",
    "RateOverrides",
    "AssumptionOverrides",
    "ModelRateOverride",
    "MetadataValue",
    "DocumentListItem",
    "DocumentDetail",
    "PageInfo",
    "ChunkInfo",
    "ChunkPage",
    "ChunkContext",
    "ContextChunk",
    "DocumentOutline",
    "OutlineHeading",
    "ChunkEnabledPatch",
    "BulkChunkEnabledPatch",
    "ChunkEnabledResult",
    "BulkChunkEnabledResponse",
    "IRBlock",
    "IRTable",
    "IRFigure",
    "IREnrichment",
    "DocumentIRModel",
    "DocumentProvenance",
    "SearchTarget",
    "SearchRequest",
    "BlockLocation",
    "SearchHint",
    "SearchHit",
    "SearchResponse",
    "ChunkBrowseRequest",
    "ChunkBrowseResponse",
    "SearchHealthSummary",
    "PipelineSurface",
    "PipelineIndexResponse",
    "PipelineDesignResponse",
    "PipelinePreset",
    "InspectResponse",
    "EditResponse",
    "StageViewResponse",
    "StageApplyResponse",
    "CollectionStageApplyResponse",
    "PreviewIrSummary",
    "PreviewChunk",
    "PreviewCost",
    "PreviewTraceNode",
    "PreviewWait",
    "PreviewResponse",
    "PreviewJobAccepted",
    "PreviewJobResult",
    "S3FootprintModel",
    "PostgresFootprintModel",
    "QdrantFootprintModel",
    "DocumentStorageModel",
    "CollectionStorageResponse",
    "DocumentSort",
    "Pagination",
    "DocumentQueryRequest",
    "DocumentGridRow",
    "DocumentQueryResponse",
    "DocumentSelector",
    "BulkDeleteResponse",
    "BulkEnabledResponse",
    "BulkReingestResponse",
    "CollectionContractSchemaResponse",
    "CollectionDescription",
    "FieldGuide",
    "SearchTargetGuide",
]
