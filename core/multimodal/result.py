"""
core/multimodal/result.py
==========================
MultimodalResult — immutable result envelope for all multimodal pipelines.
MultimodalResultBuilder — mutable builder that produces immutable results.

Design rules
------------
* MultimodalResult is frozen — immutable after construction.
* Builder follows a fluent interface; .build() produces the immutable result.
* structured_data is always a plain dict (never a nested mutable object).
* Latency fields separate routing, validation, processing, and inference.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class MultimodalResult:
    """
    Immutable result of a multimodal pipeline execution.

    Attributes
    ----------
    request_id       : Echoes MultimodalRequest.request_id.
    success          : True when the pipeline produced a usable result.
    output_text      : Primary text output (may be None for non-text outputs).
    structured_data  : Structured output dict (layout elements, table rows, etc.).
    confidence       : Confidence score [0.0, 1.0] or None if unknown.
    model_used       : model_id selected by ModelRouter.
    provider_used    : Provider name selected by ModelRouter.
    pipeline_used    : Pipeline class name that processed the request.
    routing_latency_ms  : Time from request → model selected (ms).
    validation_latency_ms : Time for media validation (ms).
    processing_latency_ms : Total time for the pipeline (excluding inference) (ms).
    inference_latency_ms  : Time for the model inference call (ms).
    total_latency_ms      : End-to-end wall time (ms).
    fallback_used    : True if a fallback path was taken.
    fallback_reason  : Description of why fallback occurred.
    error            : Error message if success=False.
    metadata         : Additional pipeline-specific metadata.
    """
    request_id:             str
    success:                bool
    output_text:            Optional[str]
    structured_data:        Dict[str, Any]
    confidence:             Optional[float]
    model_used:             Optional[str]
    provider_used:          Optional[str]
    pipeline_used:          str
    routing_latency_ms:     float
    validation_latency_ms:  float
    processing_latency_ms:  float
    inference_latency_ms:   float
    total_latency_ms:       float
    fallback_used:          bool
    fallback_reason:        Optional[str]
    error:                  Optional[str]
    metadata:               Dict[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "structured_data", dict(self.structured_data))
        object.__setattr__(self, "metadata",        dict(self.metadata))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id":            self.request_id,
            "success":               self.success,
            "output_text":           self.output_text,
            "structured_data":       dict(self.structured_data),
            "confidence":            self.confidence,
            "model_used":            self.model_used,
            "provider_used":         self.provider_used,
            "pipeline_used":         self.pipeline_used,
            "routing_latency_ms":    self.routing_latency_ms,
            "validation_latency_ms": self.validation_latency_ms,
            "processing_latency_ms": self.processing_latency_ms,
            "inference_latency_ms":  self.inference_latency_ms,
            "total_latency_ms":      self.total_latency_ms,
            "fallback_used":         self.fallback_used,
            "fallback_reason":       self.fallback_reason,
            "error":                 self.error,
            "metadata":              dict(self.metadata),
        }

    def __repr__(self) -> str:
        status = "ok" if self.success else f"FAIL({self.error})"
        return (
            f"<MultimodalResult id={self.request_id[:8]}... "
            f"status={status} "
            f"pipeline={self.pipeline_used} "
            f"model={self.model_used!r} "
            f"total_ms={self.total_latency_ms:.1f}>"
        )


class MultimodalResultBuilder:
    """
    Mutable builder for MultimodalResult.

    Usage::

        builder = MultimodalResultBuilder(request_id, "ImagePipeline")
        builder.set_output_text("A photo of a dog.")
        builder.set_confidence(0.91)
        builder.set_model("gemini-2.0-flash", "gemini")
        result = builder.build()
    """

    def __init__(self, request_id: str, pipeline_name: str) -> None:
        self._request_id  = request_id
        self._pipeline    = pipeline_name
        self._success     = False
        self._output_text: Optional[str]        = None
        self._structured:  Dict[str, Any]       = {}
        self._confidence:  Optional[float]      = None
        self._model:       Optional[str]        = None
        self._provider:    Optional[str]        = None
        self._error:       Optional[str]        = None
        self._fallback     = False
        self._fallback_why: Optional[str]       = None
        self._metadata:    Dict[str, Any]       = {}

        # Latency tracking
        self._t_start    = time.perf_counter()
        self._routing_ms  = 0.0
        self._valid_ms    = 0.0
        self._proc_ms     = 0.0
        self._infer_ms    = 0.0

    def set_success(self, value: bool = True) -> "MultimodalResultBuilder":
        self._success = value
        return self

    def set_output_text(self, text: str) -> "MultimodalResultBuilder":
        self._output_text = text
        self._success     = True
        return self

    def set_structured(self, data: Dict[str, Any]) -> "MultimodalResultBuilder":
        self._structured  = dict(data)
        return self

    def set_confidence(self, c: float) -> "MultimodalResultBuilder":
        self._confidence = max(0.0, min(1.0, float(c)))
        return self

    def set_model(self, model_id: str, provider: str) -> "MultimodalResultBuilder":
        self._model    = model_id
        self._provider = provider
        return self

    def set_error(self, msg: str) -> "MultimodalResultBuilder":
        self._error   = msg
        self._success = False
        return self

    def set_fallback(self, reason: str) -> "MultimodalResultBuilder":
        self._fallback     = True
        self._fallback_why = reason
        return self

    def set_metadata(self, key: str, value: Any) -> "MultimodalResultBuilder":
        self._metadata[key] = value
        return self

    def record_routing_latency(self, ms: float) -> "MultimodalResultBuilder":
        self._routing_ms = ms
        return self

    def record_validation_latency(self, ms: float) -> "MultimodalResultBuilder":
        self._valid_ms = ms
        return self

    def record_inference_latency(self, ms: float) -> "MultimodalResultBuilder":
        self._infer_ms = ms
        return self

    def build(self) -> MultimodalResult:
        elapsed_ms     = (time.perf_counter() - self._t_start) * 1000
        processing_ms  = elapsed_ms - self._routing_ms - self._valid_ms - self._infer_ms
        return MultimodalResult(
            request_id            = self._request_id,
            success               = self._success,
            output_text           = self._output_text,
            structured_data       = dict(self._structured),
            confidence            = self._confidence,
            model_used            = self._model,
            provider_used         = self._provider,
            pipeline_used         = self._pipeline,
            routing_latency_ms    = self._routing_ms,
            validation_latency_ms = self._valid_ms,
            processing_latency_ms = max(0.0, processing_ms),
            inference_latency_ms  = self._infer_ms,
            total_latency_ms      = elapsed_ms,
            fallback_used         = self._fallback,
            fallback_reason       = self._fallback_why,
            error                 = self._error,
            metadata              = dict(self._metadata),
        )
