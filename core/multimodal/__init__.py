"""
core/multimodal/__init__.py
============================
Public API for NEMO Multimodal Intelligence (Phase 14).

Usage
-----
    from core.multimodal import (
        MediaType, MediaObject, MediaValidationError,
        MultimodalRequest, MultimodalResult, MultimodalResultBuilder,
        MultimodalRouter, MultimodalMetrics,
        MultimodalCapabilityMap,
        ImagePipeline, OCRPipeline, DocumentLayoutPipeline,
        TablePipeline, GraphicDetectionPipeline, AudioPipeline,
        VideoPipeline, VoicePipeline, LipSyncPipeline,
        SpeechInput, SpeechOutput, VoiceCapabilities,
        DocumentEnrichmentBridge, EnrichedDocumentResult,
        register_nvidia_specialized_models,
        create_pipelines,
        MULTIMODAL_VERSION,
    )
"""
from core.multimodal.defaults   import MULTIMODAL_VERSION
from core.multimodal.media      import MediaType, MediaObject, MediaValidationError
from core.multimodal.request    import MultimodalRequest
from core.multimodal.result     import MultimodalResult, MultimodalResultBuilder
from core.multimodal.validation import MediaValidator, ValidationResult
from core.multimodal.metrics    import MultimodalMetrics
from core.multimodal.capabilities import (
    get_required_capabilities,
    pipeline_for_capabilities,
    PIPELINE_CAPABILITY_REQUIREMENTS,
)
from core.multimodal.router     import MultimodalRouter
from core.multimodal.pipeline   import (
    MultimodalPipeline,
    ImagePipeline,
    OCRPipeline,
    DocumentLayoutPipeline,
    TablePipeline,
    GraphicDetectionPipeline,
    AudioPipeline,
    VideoPipeline,
    VoicePipeline,
    LipSyncPipeline,
    SpeechInput,
    SpeechOutput,
    VoiceCapabilities,
    create_pipelines,
)
from core.multimodal.nvidia_models import (
    register_nvidia_specialized_models,
    get_nvidia_descriptor_by_id,
    list_nvidia_model_ids,
)
from core.multimodal.document_enrichment import (
    DocumentEnrichmentBridge,
    EnrichedDocumentResult,
)

__all__ = [
    # Version
    "MULTIMODAL_VERSION",
    # Media
    "MediaType",
    "MediaObject",
    "MediaValidationError",
    # Request
    "MultimodalRequest",
    # Result
    "MultimodalResult",
    "MultimodalResultBuilder",
    # Validation
    "MediaValidator",
    "ValidationResult",
    # Metrics
    "MultimodalMetrics",
    # Capabilities
    "get_required_capabilities",
    "pipeline_for_capabilities",
    "PIPELINE_CAPABILITY_REQUIREMENTS",
    # Router (adapter)
    "MultimodalRouter",
    # Pipelines
    "MultimodalPipeline",
    "ImagePipeline",
    "OCRPipeline",
    "DocumentLayoutPipeline",
    "TablePipeline",
    "GraphicDetectionPipeline",
    "AudioPipeline",
    "VideoPipeline",
    "VoicePipeline",
    "LipSyncPipeline",
    # Voice interfaces
    "SpeechInput",
    "SpeechOutput",
    "VoiceCapabilities",
    # Factory
    "create_pipelines",
    # NVIDIA
    "register_nvidia_specialized_models",
    "get_nvidia_descriptor_by_id",
    "list_nvidia_model_ids",
    # Document enrichment
    "DocumentEnrichmentBridge",
    "EnrichedDocumentResult",
]
