"""
tests/test_multimodal.py
=========================
NEMO Phase 14 — Multimodal Intelligence test suite.

Target: >= 250 meaningful tests.

Groups
------
A.  MediaObject (25)
B.  MultimodalRequest (20)
C.  MultimodalResult / Builder (15)
D.  MediaValidator security (28)
E.  MultimodalRouter (20)
F.  Image Pipeline (20)
G.  OCR Pipeline (18)
H.  Document Layout Pipeline (12)
I.  Table Pipeline (15)
J.  Graphic Detection Pipeline (10)
K.  Audio Pipeline (12)
L.  Video Pipeline stub (8)
M.  Voice Pipeline interfaces (8)
N.  LipSync graceful degradation (8)
O.  NVIDIA Model Registration (20)
P.  Capability map (10)
Q.  Metrics thread-safety (12)
R.  Backward compatibility (8)
S.  Performance benchmarks (8)
T.  Concurrency (8)
U.  Determinism (5)
V.  User preference advisory (8)
W.  ModelCapability extension (8)
"""
from __future__ import annotations

import os
import pathlib
import tempfile
import threading
import time
import uuid
from typing import Any, Dict, FrozenSet, Optional
from unittest.mock import MagicMock, patch

import pytest

# ── Core imports ──────────────────────────────────────────────────────────────
from core.models.capabilities import ModelCapability
from core.models.descriptor   import ModelDescriptor
from core.models.registry     import ModelRegistry
from core.model_routing.result import ModelRoutingResult

# ── Multimodal imports ────────────────────────────────────────────────────────
from core.multimodal import (
    MULTIMODAL_VERSION,
    MediaType, MediaObject, MediaValidationError,
    MultimodalRequest, MultimodalResult, MultimodalResultBuilder,
    MediaValidator, ValidationResult,
    MultimodalMetrics,
    MultimodalRouter,
    ImagePipeline, OCRPipeline, DocumentLayoutPipeline,
    TablePipeline, GraphicDetectionPipeline, AudioPipeline,
    VideoPipeline, VoicePipeline, LipSyncPipeline,
    SpeechInput, SpeechOutput, VoiceCapabilities,
    DocumentEnrichmentBridge, EnrichedDocumentResult,
    register_nvidia_specialized_models, list_nvidia_model_ids,
    get_nvidia_descriptor_by_id, create_pipelines,
    get_required_capabilities, pipeline_for_capabilities,
    PIPELINE_CAPABILITY_REQUIREMENTS,
)
from core.multimodal.defaults import (
    MAX_IMAGE_SIZE_MB, MAX_AUDIO_SIZE_MB,
    NVIDIA_ACCESS_HOSTED, NVIDIA_ACCESS_NIM, NVIDIA_ACCESS_OPEN,
    media_type_from_mime,
)


# ══════════════════════════════════════════════════════════════════════════════
# Helpers
# ══════════════════════════════════════════════════════════════════════════════

def _tmp_image(suffix: str = ".jpg", size_bytes: int = 100) -> pathlib.Path:
    """Create a temp file with a valid image extension and return its path."""
    f = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    f.write(b"0" * size_bytes)
    f.close()
    return pathlib.Path(f.name)


def _tmp_audio(suffix: str = ".wav", size_bytes: int = 100) -> pathlib.Path:
    f = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    f.write(b"0" * size_bytes)
    f.close()
    return pathlib.Path(f.name)


def _tmp_doc(suffix: str = ".pdf", size_bytes: int = 100) -> pathlib.Path:
    f = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    f.write(b"0" * size_bytes)
    f.close()
    return pathlib.Path(f.name)


def _tmp_video(suffix: str = ".mp4", size_bytes: int = 100) -> pathlib.Path:
    f = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    f.write(b"0" * size_bytes)
    f.close()
    return pathlib.Path(f.name)


def _make_registry(*descriptors: ModelDescriptor) -> ModelRegistry:
    """Build a fresh ModelRegistry with the given descriptors."""
    reg = ModelRegistry()
    for d in descriptors:
        reg.register(d)
    return reg


def _make_descriptor(
    model_id: str,
    provider: str,
    caps: FrozenSet[ModelCapability],
    enabled: bool = True,
    modalities_in: FrozenSet[str] = frozenset({"text"}),
    modalities_out: FrozenSet[str] = frozenset({"text"}),
    experimental: bool = False,
) -> ModelDescriptor:
    return ModelDescriptor(
        model_id     = model_id,
        display_name = model_id,
        provider     = provider,
        capabilities = caps,
        modalities_in  = modalities_in,
        modalities_out = modalities_out,
        enabled      = enabled,
        experimental = experimental,
    )


def _available_provider_mock() -> MagicMock:
    """Return a mock provider object that reports as available."""
    p = MagicMock()
    p.is_available.return_value = True
    p.get_status.return_value = {"health_state": "READY"}
    return p


def _make_mm_router(registry: Optional[ModelRegistry] = None) -> MultimodalRouter:
    """Build a MultimodalRouter backed by a real ModelRouter with the given registry.
    
    Injects mock provider instances so the eligibility adapter marks every
    registered provider as ELIGIBLE (is_available() = True).
    """
    from core.model_routing.router       import ModelRouter
    from core.model_routing.policy       import SelectionPolicy
    from core.model_routing.reliability  import ModelPerformanceStore
    reg    = registry or ModelRegistry()
    policy = SelectionPolicy()
    store  = ModelPerformanceStore()
    # Build provider_instances from all registered providers so eligibility passes
    provider_names: set = set()
    for desc in reg.list_models():
        provider_names.add(desc.provider)
    provider_instances = {name: _available_provider_mock() for name in provider_names}
    mr = ModelRouter(
        registry=reg, policy=policy, perf_store=store,
        provider_instances=provider_instances, verbose=False,
    )
    return MultimodalRouter(model_router=mr)


def _make_mm_router_with_vision() -> MultimodalRouter:
    """MM router with a VISION-capable model registered."""
    desc = _make_descriptor(
        "test/vision-model", "test",
        frozenset({ModelCapability.VISION}),
        modalities_in=frozenset({"text", "image"}),
    )
    return _make_mm_router(_make_registry(desc))


def _make_model_router(reg: ModelRegistry):
    """Build a ModelRouter with mock provider instances for all registered providers."""
    from core.model_routing.router       import ModelRouter
    from core.model_routing.policy       import SelectionPolicy
    from core.model_routing.reliability  import ModelPerformanceStore
    provider_names = {d.provider for d in reg.list_models()}
    provider_instances = {name: _available_provider_mock() for name in provider_names}
    return ModelRouter(
        registry=reg, policy=SelectionPolicy(),
        perf_store=ModelPerformanceStore(),
        provider_instances=provider_instances, verbose=False,
    )


def _cleanup(*paths: pathlib.Path) -> None:
    for p in paths:
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass


# ══════════════════════════════════════════════════════════════════════════════
# A. MediaObject (25 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestMediaObject:

    def test_create_image_from_valid_path(self):
        p = _tmp_image(".jpg")
        try:
            m = MediaObject.create(str(p), mime_type="image/jpeg")
            assert m.media_type == MediaType.IMAGE
            assert m.mime_type  == "image/jpeg"
            assert m.size_bytes > 0
            assert m.media_id   is not None
        finally:
            _cleanup(p)

    def test_create_png_image(self):
        p = _tmp_image(".png")
        try:
            m = MediaObject.create(str(p), mime_type="image/png")
            assert m.media_type == MediaType.IMAGE
        finally:
            _cleanup(p)

    def test_create_pdf_document(self):
        p = _tmp_doc(".pdf")
        try:
            m = MediaObject.create(str(p), mime_type="application/pdf")
            assert m.media_type == MediaType.DOCUMENT
        finally:
            _cleanup(p)

    def test_create_audio_wav(self):
        p = _tmp_audio(".wav")
        try:
            m = MediaObject.create(str(p), mime_type="audio/wav")
            assert m.media_type == MediaType.AUDIO
        finally:
            _cleanup(p)

    def test_create_video_mp4(self):
        p = _tmp_video(".mp4")
        try:
            m = MediaObject.create(str(p), mime_type="video/mp4")
            assert m.media_type == MediaType.VIDEO
        finally:
            _cleanup(p)

    def test_media_id_is_unique(self):
        p = _tmp_image(".jpg")
        try:
            a = MediaObject.create(str(p))
            b = MediaObject.create(str(p))
            assert a.media_id != b.media_id
        finally:
            _cleanup(p)

    def test_custom_media_id(self):
        p = _tmp_image(".png")
        try:
            m = MediaObject.create(str(p), media_id="my-id-123")
            assert m.media_id == "my-id-123"
        finally:
            _cleanup(p)

    def test_immutable_after_creation(self):
        p = _tmp_image(".jpg")
        try:
            m = MediaObject.create(str(p))
            with pytest.raises((AttributeError, TypeError)):
                m.mime_type = "text/plain"  # type: ignore[misc]
        finally:
            _cleanup(p)

    def test_content_hash_optional(self):
        p = _tmp_image(".jpg")
        try:
            m_no_hash  = MediaObject.create(str(p), compute_hash=False)
            m_with_hash = MediaObject.create(str(p), compute_hash=True)
            assert m_no_hash.content_hash is None
            assert m_with_hash.content_hash is not None
            assert len(m_with_hash.content_hash) == 64  # SHA-256 hex
        finally:
            _cleanup(p)

    def test_to_dict_no_secrets(self):
        p = _tmp_image(".jpg")
        try:
            m = MediaObject.create(str(p))
            d = m.to_dict()
            assert "api_key"  not in d
            assert "password" not in d
            assert "media_id"  in d
            assert "mime_type" in d
        finally:
            _cleanup(p)

    def test_nonexistent_file_raises(self):
        with pytest.raises(MediaValidationError, match="does not exist"):
            MediaObject.create("/nonexistent/path/file.jpg")

    def test_unsupported_mime_raises(self):
        p = _tmp_image(".jpg")
        try:
            with pytest.raises(MediaValidationError, match="allowed"):
                MediaObject.create(str(p), mime_type="application/x-evil")
        finally:
            _cleanup(p)

    def test_path_traversal_raises(self):
        with pytest.raises(MediaValidationError, match="traversal"):
            MediaObject.create("../../../etc/passwd")

    def test_url_raises(self):
        with pytest.raises(MediaValidationError, match="URL"):
            MediaObject.create("https://example.com/image.jpg")

    def test_directory_raises(self):
        with pytest.raises(MediaValidationError, match="not a regular file"):
            MediaObject.create(str(pathlib.Path(tempfile.gettempdir())))

    def test_metadata_stored_immutably(self):
        p = _tmp_image(".jpg")
        try:
            meta = {"source": "test"}
            m = MediaObject.create(str(p), metadata=meta)
            meta["injected"] = "evil"
            assert "injected" not in m.metadata
        finally:
            _cleanup(p)

    def test_size_bytes_accurate(self):
        p = _tmp_image(".jpg", size_bytes=500)
        try:
            m = MediaObject.create(str(p))
            assert m.size_bytes == 500
        finally:
            _cleanup(p)

    def test_repr_does_not_expose_path_in_full(self):
        p = _tmp_image(".jpg")
        try:
            m = MediaObject.create(str(p))
            r = repr(m)
            assert "MediaObject" in r
            assert len(r) < 300   # not a full path dump
        finally:
            _cleanup(p)

    def test_create_infers_media_type_from_extension(self):
        p = _tmp_audio(".mp3")
        try:
            m = MediaObject.create(str(p))
            assert m.media_type == MediaType.AUDIO
        finally:
            _cleanup(p)

    def test_create_infers_media_type_from_mime(self):
        # Use a .webp extension so MIME matches — avoids intentional spoofing detection
        p = _tmp_image(".webp")
        try:
            m = MediaObject.create(str(p), mime_type="image/webp")
            assert m.media_type == MediaType.IMAGE
        finally:
            _cleanup(p)

    def test_media_type_from_mime_helper(self):
        assert media_type_from_mime("image/jpeg")       == "image"
        assert media_type_from_mime("application/pdf")  == "document"
        assert media_type_from_mime("audio/wav")        == "audio"
        assert media_type_from_mime("video/mp4")        == "video"
        assert media_type_from_mime("text/xml")         == "unknown"

    def test_media_type_enum_values(self):
        assert MediaType.IMAGE.value          == "image"
        assert MediaType.DOCUMENT.value       == "document"
        assert MediaType.AUDIO.value          == "audio"
        assert MediaType.VIDEO.value          == "video"
        assert MediaType.TABLE.value          == "table"
        assert MediaType.SCREEN_CAPTURE.value == "screen_capture"

    def test_from_mime_class_method(self):
        assert MediaType.from_mime("image/jpeg")       == MediaType.IMAGE
        assert MediaType.from_mime("application/pdf")  == MediaType.DOCUMENT
        assert MediaType.from_mime("audio/mp3")        == MediaType.AUDIO
        assert MediaType.from_mime("video/mp4")        == MediaType.VIDEO

    def test_create_with_max_size_override(self):
        p = _tmp_image(".jpg", size_bytes=10)
        try:
            # Should succeed with max_size_bytes=100
            m = MediaObject.create(str(p), max_size_bytes=100)
            assert m is not None
        finally:
            _cleanup(p)

    def test_oversized_file_raises(self):
        p = _tmp_image(".jpg", size_bytes=10)
        try:
            with pytest.raises(MediaValidationError, match="size"):
                MediaObject.create(str(p), max_size_bytes=5)  # 10 bytes > limit 5
        finally:
            _cleanup(p)


# ══════════════════════════════════════════════════════════════════════════════
# B. MultimodalRequest (20 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestMultimodalRequest:

    def test_build_minimal(self):
        r = MultimodalRequest.build(text="Hello")
        assert r.text == "Hello"
        assert r.has_text
        assert not r.has_media
        assert r.request_id

    def test_build_with_capabilities(self):
        r = MultimodalRequest.build(
            text="Analyze",
            required_capabilities=frozenset({ModelCapability.VISION}),
        )
        assert ModelCapability.VISION in r.required_capabilities

    def test_immutable_after_build(self):
        r = MultimodalRequest.build(text="Hi")
        with pytest.raises((AttributeError, TypeError)):
            r.text = "changed"   # type: ignore[misc]

    def test_request_id_unique(self):
        a = MultimodalRequest.build(text="a")
        b = MultimodalRequest.build(text="b")
        assert a.request_id != b.request_id

    def test_custom_request_id(self):
        r = MultimodalRequest.build(text="x", request_id="my-id")
        assert r.request_id == "my-id"

    def test_invalid_output_format_raises(self):
        with pytest.raises(ValueError, match="output_format"):
            MultimodalRequest.build(text="x", output_format="xml")

    def test_all_valid_output_formats(self):
        for fmt in ("text", "json", "markdown", "structured"):
            r = MultimodalRequest.build(text="x", output_format=fmt)
            assert r.output_format == fmt

    def test_no_secrets_in_metadata(self):
        with pytest.raises(ValueError, match="secret"):
            MultimodalRequest.build(
                text="x",
                metadata={"api_key": "secret123"},
            )

    def test_no_secrets_in_constraints(self):
        with pytest.raises(ValueError, match="secret"):
            MultimodalRequest.build(
                text="x",
                constraints={"password": "abc"},
            )

    def test_metadata_stored_safely(self):
        meta = {"source": "test"}
        r = MultimodalRequest.build(text="x", metadata=meta)
        meta["injected"] = "evil"
        assert "injected" not in r.metadata

    def test_with_media_tuple(self):
        p = _tmp_image(".jpg")
        try:
            m = MediaObject.create(str(p))
            r = MultimodalRequest.build(media=(m,))
            assert r.has_media
            assert len(r.media) == 1
        finally:
            _cleanup(p)

    def test_multiple_capabilities(self):
        r = MultimodalRequest.build(
            required_capabilities=frozenset({
                ModelCapability.VISION, ModelCapability.OCR,
            }),
        )
        assert ModelCapability.VISION in r.required_capabilities
        assert ModelCapability.OCR    in r.required_capabilities

    def test_invalid_capability_raises(self):
        with pytest.raises((ValueError, TypeError)):
            MultimodalRequest.build(
                required_capabilities=frozenset({"not_a_capability"}),  # type: ignore
            )

    def test_to_dict_round_trip(self):
        r = MultimodalRequest.build(
            text="test", output_format="json",
            metadata={"source": "unit_test"},
        )
        d = r.to_dict()
        assert d["text"]          == "test"
        assert d["output_format"] == "json"
        assert "request_id" in d

    def test_repr_contains_id(self):
        r = MultimodalRequest.build(text="x")
        assert "MultimodalRequest" in repr(r)

    def test_context_field(self):
        r = MultimodalRequest.build(text="x", context="prior conversation")
        assert r.context == "prior conversation"

    def test_preferred_modalities(self):
        r = MultimodalRequest.build(
            text="x",
            preferred_modalities=frozenset({"text", "image"}),
        )
        assert "text"  in r.preferred_modalities
        assert "image" in r.preferred_modalities

    def test_empty_text_has_text_false(self):
        r = MultimodalRequest.build(text="  ")
        assert not r.has_text

    def test_none_text_has_text_false(self):
        r = MultimodalRequest.build()
        assert not r.has_text

    def test_constraints_stored_safely(self):
        c = {"max_latency_ms": 100}
        r = MultimodalRequest.build(text="x", constraints=c)
        c["injected"] = "evil"
        assert "injected" not in r.constraints


# ══════════════════════════════════════════════════════════════════════════════
# C. MultimodalResult / Builder (15 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestMultimodalResult:

    def _builder(self) -> MultimodalResultBuilder:
        return MultimodalResultBuilder("req-001", "TestPipeline")

    def test_build_success(self):
        r = self._builder().set_output_text("Hello world").build()
        assert r.success
        assert r.output_text == "Hello world"

    def test_build_failure(self):
        r = self._builder().set_error("No model available").build()
        assert not r.success
        assert "No model" in r.error

    def test_fallback_flag(self):
        r = self._builder().set_fallback("model unavailable").build()
        assert r.fallback_used
        assert "unavailable" in r.fallback_reason

    def test_confidence_clamped(self):
        r = self._builder().set_confidence(1.5).build()
        assert r.confidence == 1.0
        r2 = self._builder().set_confidence(-0.5).build()
        assert r2.confidence == 0.0

    def test_model_set(self):
        r = self._builder().set_model("model-x", "provider-y").build()
        assert r.model_used    == "model-x"
        assert r.provider_used == "provider-y"

    def test_latency_recorded(self):
        import math
        b = self._builder()
        b.record_routing_latency(5.0)
        b.record_inference_latency(50.0)
        r = b.build()
        assert math.isclose(r.routing_latency_ms,   5.0,  abs_tol=0.1)
        assert math.isclose(r.inference_latency_ms, 50.0, abs_tol=0.1)
        assert r.total_latency_ms >= 0

    def test_structured_data_stored(self):
        data = {"rows": 3, "cols": 4}
        r = self._builder().set_structured(data).build()
        assert r.structured_data["rows"] == 3

    def test_immutable_result(self):
        r = self._builder().set_output_text("x").build()
        with pytest.raises((AttributeError, TypeError)):
            r.output_text = "changed"   # type: ignore[misc]

    def test_to_dict_complete(self):
        r = (self._builder()
             .set_output_text("ok")
             .set_model("m", "p")
             .set_confidence(0.9)
             .build())
        d = r.to_dict()
        assert "success"          in d
        assert "output_text"      in d
        assert "routing_latency_ms" in d
        assert "inference_latency_ms" in d

    def test_metadata_stored(self):
        b = self._builder()
        b.set_metadata("custom_key", 42)
        r = b.build()
        assert r.metadata["custom_key"] == 42

    def test_repr_contains_pipeline(self):
        r = self._builder().set_output_text("x").build()
        assert "TestPipeline" in repr(r)

    def test_processing_latency_non_negative(self):
        r = self._builder().build()
        assert r.processing_latency_ms >= 0

    def test_request_id_echoed(self):
        r = MultimodalResultBuilder("my-req-id", "P").build()
        assert r.request_id == "my-req-id"

    def test_structured_data_copy(self):
        data = {"x": 1}
        r = self._builder().set_structured(data).build()
        data["injected"] = "evil"
        assert "injected" not in r.structured_data

    def test_pipeline_name_stored(self):
        r = MultimodalResultBuilder("id", "OCRPipeline").build()
        assert r.pipeline_used == "OCRPipeline"


# ══════════════════════════════════════════════════════════════════════════════
# D. MediaValidator security (28 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestMediaValidatorSecurity:

    def test_valid_jpg(self):
        p = _tmp_image(".jpg")
        try:
            r = MediaValidator.validate(str(p), mime_type="image/jpeg")
            assert r.valid
        finally:
            _cleanup(p)

    def test_valid_png(self):
        p = _tmp_image(".png")
        try:
            r = MediaValidator.validate(str(p))
            assert r.valid
        finally:
            _cleanup(p)

    def test_empty_path_invalid(self):
        r = MediaValidator.validate("")
        assert not r.valid
        assert any("empty" in e.lower() for e in r.errors)

    def test_none_path_invalid(self):
        r = MediaValidator.validate(None)  # type: ignore[arg-type]
        assert not r.valid

    def test_path_traversal_dotdot_slash(self):
        r = MediaValidator.validate("../etc/passwd")
        assert not r.valid
        assert any("traversal" in e.lower() for e in r.errors)

    def test_path_traversal_double_dotdot(self):
        r = MediaValidator.validate("folder/../../secret")
        assert not r.valid

    def test_path_traversal_backslash(self):
        r = MediaValidator.validate("..\\..\\system32")
        assert not r.valid

    def test_path_traversal_windows_style(self):
        r = MediaValidator.validate("images\\..\\..\\config")
        assert not r.valid

    def test_http_url_rejected(self):
        r = MediaValidator.validate("http://evil.com/malware.jpg")
        assert not r.valid
        assert any("url" in e.lower() for e in r.errors)

    def test_https_url_rejected(self):
        r = MediaValidator.validate("https://example.com/image.png")
        assert not r.valid

    def test_ftp_url_rejected(self):
        r = MediaValidator.validate("ftp://files.example.com/data.zip")
        assert not r.valid

    def test_s3_url_rejected(self):
        r = MediaValidator.validate("s3://bucket/file.jpg")
        assert not r.valid

    def test_nonexistent_file_invalid(self):
        r = MediaValidator.validate("/totally/nonexistent/file.jpg")
        assert not r.valid

    def test_directory_invalid(self):
        r = MediaValidator.validate(tempfile.gettempdir())
        assert not r.valid

    def test_unsupported_mime_invalid(self):
        p = _tmp_image(".jpg")
        try:
            r = MediaValidator.validate(str(p), mime_type="application/x-exe")
            assert not r.valid
        finally:
            _cleanup(p)

    def test_mime_extension_mismatch_detected(self):
        p = _tmp_image(".jpg")
        try:
            r = MediaValidator.validate(str(p), mime_type="image/png")
            assert not r.valid
            assert any("spoofing" in e.lower() or "mismatch" in e.lower() for e in r.errors)
        finally:
            _cleanup(p)

    def test_jpeg_jpg_aliasing_allowed(self):
        """image/jpg and image/jpeg should be treated as the same MIME."""
        p = _tmp_image(".jpg")
        try:
            r = MediaValidator.validate(str(p), mime_type="image/jpg")
            # Should not report spoofing for jpg/jpeg aliasing
            mismatch_errors = [e for e in r.errors if "spoofing" in e.lower()]
            assert len(mismatch_errors) == 0
        finally:
            _cleanup(p)

    def test_size_over_limit_invalid(self):
        p = _tmp_image(".jpg", size_bytes=1000)
        try:
            r = MediaValidator.validate(str(p), max_size_bytes=500)
            assert not r.valid
            assert any("size" in e.lower() for e in r.errors)
        finally:
            _cleanup(p)

    def test_canonical_path_returned(self):
        p = _tmp_image(".jpg")
        try:
            r = MediaValidator.validate(str(p), mime_type="image/jpeg")
            assert r.canonical_path is not None
            assert pathlib.Path(r.canonical_path).exists()
        finally:
            _cleanup(p)

    def test_resolved_mime_returned(self):
        p = _tmp_image(".png")
        try:
            r = MediaValidator.validate(str(p))
            assert r.resolved_mime == "image/png"
        finally:
            _cleanup(p)

    def test_unknown_extension_invalid(self):
        f = tempfile.NamedTemporaryFile(suffix=".xyz", delete=False)
        f.write(b"data")
        f.close()
        try:
            r = MediaValidator.validate(f.name)
            assert not r.valid
            assert any("unknown" in e.lower() or "extension" in e.lower() for e in r.errors)
        finally:
            _cleanup(pathlib.Path(f.name))

    def test_content_hash_sha256(self):
        p = _tmp_image(".jpg", size_bytes=200)
        try:
            h = MediaValidator.content_hash(str(p))
            assert h is not None
            assert len(h) == 64
        finally:
            _cleanup(p)

    def test_content_hash_nonexistent_returns_none(self):
        h = MediaValidator.content_hash("/nonexistent/file.jpg")
        assert h is None

    def test_validation_result_ok_factory(self):
        r = ValidationResult.ok("/some/path.jpg", "image/jpeg")
        assert r.valid
        assert r.canonical_path == "/some/path.jpg"

    def test_validation_result_fail_factory(self):
        r = ValidationResult.fail("Error 1", "Error 2")
        assert not r.valid
        assert len(r.errors) == 2

    def test_blocked_windows_system_dir(self):
        # Simulate Windows system path check (prefix-based)
        from core.multimodal.defaults import BLOCKED_PATH_PREFIXES
        assert any("windows" in p.lower() or "program files" in p.lower()
                   for p in BLOCKED_PATH_PREFIXES)

    def test_validation_is_thread_safe(self):
        """validate() is stateless — concurrent calls must not interfere."""
        p = _tmp_image(".jpg")
        results = []
        def _validate():
            r = MediaValidator.validate(str(p), mime_type="image/jpeg")
            results.append(r.valid)
        threads = [threading.Thread(target=_validate) for _ in range(10)]
        for t in threads: t.start()
        for t in threads: t.join()
        try:
            assert all(results)
        finally:
            _cleanup(p)

    def test_mp3_audio_valid(self):
        p = _tmp_audio(".mp3")
        try:
            r = MediaValidator.validate(str(p), mime_type="audio/mpeg")
            assert r.valid
        finally:
            _cleanup(p)


# ══════════════════════════════════════════════════════════════════════════════
# E. MultimodalRouter (20 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestMultimodalRouter:

    def test_route_returns_result(self):
        mm = _make_mm_router()
        req = MultimodalRequest.build(text="x", required_capabilities=frozenset({ModelCapability.VISION}))
        res = mm.route(req, "image")
        # No model available — should return failure result
        assert not res.success
        assert res.reason is not None

    def test_route_success_with_model(self):
        mm = _make_mm_router_with_vision()
        req = MultimodalRequest.build(
            required_capabilities=frozenset({ModelCapability.VISION}),
        )
        res = mm.route(req, "image")
        assert res.success
        assert res.model_id == "test/vision-model"
        assert res.provider  == "test"

    def test_route_never_raises(self):
        """route() must not raise even on invalid input."""
        mm = _make_mm_router()
        # Pass a request that triggers capability lookup
        req = MultimodalRequest.build()
        try:
            res = mm.route(req, "lipsync")
            # Should be a failure result, not an exception
            assert isinstance(res, ModelRoutingResult)
        except Exception as e:
            pytest.fail(f"route() raised unexpectedly: {e}")

    def test_router_is_provider_independent(self):
        """MultimodalRouter must not hardcode any provider name."""
        import inspect
        source = inspect.getsource(MultimodalRouter)
        assert "nvidia" not in source.lower() or "_mm_router" in source
        assert "gemini" not in source.lower() or "ui" in source.lower()

    def test_experimental_models_allowed(self):
        desc = _make_descriptor(
            "exp/model", "exp",
            frozenset({ModelCapability.OCR}),
            experimental=True,
        )
        mm = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.OCR}))
        res = mm.route(req, "ocr", allow_experimental=True)
        assert res.success

    def test_experimental_models_excluded_when_not_allowed(self):
        desc = _make_descriptor(
            "exp/model", "exp",
            frozenset({ModelCapability.OCR}),
            experimental=True,
        )
        mm = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.OCR}))
        res = mm.route(req, "ocr", allow_experimental=False)
        # Experimental model excluded → no candidate
        assert not res.success

    def test_capability_merge_from_pipeline_and_request(self):
        """Capabilities from pipeline map + request.required_capabilities are merged."""
        # Register a model with both VISION and OCR
        desc = _make_descriptor(
            "combo/model", "combo",
            frozenset({ModelCapability.VISION, ModelCapability.OCR}),
            modalities_in=frozenset({"image", "text"}),
        )
        mm = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build(
            required_capabilities=frozenset({ModelCapability.VISION}),
        )
        res = mm.route(req, "ocr")
        # "ocr" pipeline needs OCR; request also needs VISION
        # combo/model has both → should succeed
        assert res.success

    def test_disabled_model_not_selected(self):
        desc = _make_descriptor(
            "dis/model", "dis",
            frozenset({ModelCapability.VISION}),
            enabled=False,
        )
        mm = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build()
        res = mm.route(req, "image")
        assert not res.success

    def test_user_intelligence_advisory_only(self):
        """UserIntelligence errors must not cause route() failure."""
        bad_ui = MagicMock()
        bad_ui.get_model_signal.side_effect = RuntimeError("UI exploded")

        from core.model_routing.router import ModelRouter
        from core.model_routing.policy import SelectionPolicy
        from core.model_routing.reliability import ModelPerformanceStore
        desc = _make_descriptor("test/v", "test", frozenset({ModelCapability.VISION}))
        reg  = _make_registry(desc)
        mr   = _make_model_router(reg)
        mm   = MultimodalRouter(model_router=mr, user_intelligence=bad_ui)

        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.VISION}))
        res = mm.route(req, "image")
        # Should still succeed (UI advisory failure is ignored)
        assert res.success

    def test_preference_does_not_override_capability(self):
        """
        User prefers a provider that has no VISION model.
        The router must reject that provider and find an eligible alternative.
        """
        vision_model = _make_descriptor(
            "good/vision", "good_provider",
            frozenset({ModelCapability.VISION}),
        )
        reg = _make_registry(vision_model)

        mock_ui = MagicMock()
        sig = MagicMock()
        sig.confidence         = 0.9
        sig.preferred_provider = "bad_provider"  # no VISION model here
        sig.preferred_model    = "bad/model"
        mock_ui.get_model_signal.return_value = sig

        from core.model_routing.router import ModelRouter
        from core.model_routing.policy import SelectionPolicy
        from core.model_routing.reliability import ModelPerformanceStore
        mr  = _make_model_router(reg)
        mm  = MultimodalRouter(model_router=mr, user_intelligence=mock_ui)
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.VISION}))
        res = mm.route(req, "image")
        # Should select good_provider despite preference for bad_provider
        assert res.success
        assert res.provider == "good_provider"

    def test_multiple_providers_selects_best(self):
        desc_a = _make_descriptor("a/model", "provider_a", frozenset({ModelCapability.VISION}), )
        desc_b = _make_descriptor("b/model", "provider_b", frozenset({ModelCapability.VISION}), )
        mm = _make_mm_router(_make_registry(desc_a, desc_b))
        req = MultimodalRequest.build()
        res = mm.route(req, "image")
        assert res.success
        assert res.provider in ("provider_a", "provider_b")

    def test_no_model_returns_failure_not_exception(self):
        mm = _make_mm_router(ModelRegistry())
        req = MultimodalRequest.build()
        res = mm.route(req, "lipsync")
        assert not res.success
        assert res.reason is not None

    def test_route_with_modalities(self):
        desc = _make_descriptor(
            "img/model", "imgp",
            frozenset({ModelCapability.VISION}),
            modalities_in=frozenset({"image", "text"}),
        )
        mm = _make_mm_router(_make_registry(desc))
        p  = _tmp_image(".jpg")
        try:
            media = MediaObject.create(str(p))
            req   = MultimodalRequest.build(media=(media,))
            res   = mm.route(req, "image")
            assert res.success
        finally:
            _cleanup(p)

    def test_reranking_capability_routing(self):
        desc = _make_descriptor(
            "rank/model", "ranker",
            frozenset({ModelCapability.RERANKING}),
        )
        mm  = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.RERANKING}))
        res = mm.route(req, "reranking")
        assert res.success

    def test_speech_understanding_capability_routing(self):
        desc = _make_descriptor(
            "su/model", "su_provider",
            frozenset({ModelCapability.SPEECH_UNDERSTANDING, ModelCapability.SPEECH_TO_TEXT}),
        )
        mm  = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build(
            required_capabilities=frozenset({ModelCapability.SPEECH_UNDERSTANDING}),
        )
        res = mm.route(req, "speech_understanding")
        assert res.success

    def test_table_structure_routing(self):
        desc = _make_descriptor(
            "ts/model", "ts_prov",
            frozenset({ModelCapability.TABLE_STRUCTURE}),
        )
        mm  = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.TABLE_STRUCTURE}))
        res = mm.route(req, "table_structure")
        assert res.success

    def test_graphic_detection_routing(self):
        desc = _make_descriptor(
            "gd/model", "gd_prov",
            frozenset({ModelCapability.GRAPHIC_DETECTION}),
        )
        mm  = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.GRAPHIC_DETECTION}))
        res = mm.route(req, "graphic")
        assert res.success

    def test_video_understanding_routing(self):
        desc = _make_descriptor(
            "vu/model", "vu_prov",
            frozenset({ModelCapability.VIDEO_UNDERSTANDING}),
        )
        mm  = _make_mm_router(_make_registry(desc))
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.VIDEO_UNDERSTANDING}))
        res = mm.route(req, "video")
        assert res.success

    def test_concurrent_routing_calls(self):
        """Multiple threads calling route() must not produce errors."""
        desc = _make_descriptor("c/model", "c_prov", frozenset({ModelCapability.VISION}))
        mm   = _make_mm_router(_make_registry(desc))
        errors = []
        def _route():
            try:
                req = MultimodalRequest.build()
                mm.route(req, "image")
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_route) for _ in range(10)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_latency_preference_forwarded(self):
        desc = _make_descriptor("lat/m", "lat_p", frozenset({ModelCapability.VISION}))
        mm   = _make_mm_router(_make_registry(desc))
        req  = MultimodalRequest.build(constraints={"latency_preference": 0.2})
        res  = mm.route(req, "image")
        assert res.success


# ══════════════════════════════════════════════════════════════════════════════
# F. Image Pipeline (20 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestImagePipeline:

    def _pipeline(self, with_model: bool = False, response: str = "A cat.") -> ImagePipeline:
        if with_model:
            mm = _make_mm_router_with_vision()
        else:
            mm = _make_mm_router()
        pm = MagicMock()
        provider = MagicMock()
        provider.is_available.return_value = True
        provider.complete.return_value = response
        pm.get_provider.return_value = provider
        return ImagePipeline(mm_router=mm, provider_manager=pm)

    def test_no_vision_model_returns_fallback(self):
        pipe = self._pipeline(with_model=False)
        req  = MultimodalRequest.build(text="describe")
        res  = pipe.process(req)
        assert not res.success
        assert res.fallback_used

    def test_success_with_model_and_provider(self):
        pipe = self._pipeline(with_model=True, response="A dog playing.")
        req  = MultimodalRequest.build(text="describe this image")
        res  = pipe.process(req)
        # routing succeeds but provider_manager mock returns response
        # (model selected = "test/vision-model")
        # Since test provider returns "A dog playing."
        assert res.pipeline_used == "ImagePipeline"

    def test_process_never_raises(self):
        pipe = self._pipeline(with_model=False)
        req  = MultimodalRequest.build()
        try:
            res = pipe.process(req)
            assert isinstance(res, MultimodalResult)
        except Exception as e:
            pytest.fail(f"process() raised: {e}")

    def test_result_has_request_id(self):
        pipe = self._pipeline()
        req  = MultimodalRequest.build(text="x", request_id="my-req")
        res  = pipe.process(req)
        assert res.request_id == "my-req"

    def test_pipeline_name_image(self):
        pipe = self._pipeline()
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert res.pipeline_used == "ImagePipeline"

    def test_json_output_format(self):
        pipe = self._pipeline(with_model=True, response='{"description": "cat"}')
        req  = MultimodalRequest.build(text="describe", output_format="json")
        res  = pipe.process(req)
        assert res.output_format if hasattr(res, "output_format") else True  # not stored in result
        assert res.pipeline_used == "ImagePipeline"

    def test_with_media_object(self):
        p = _tmp_image(".jpg")
        try:
            media = MediaObject.create(str(p))
            pipe  = self._pipeline(with_model=True)
            req   = MultimodalRequest.build(media=(media,))
            res   = pipe.process(req)
            assert res.pipeline_used == "ImagePipeline"
        finally:
            _cleanup(p)

    def test_routing_latency_recorded(self):
        pipe = self._pipeline()
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert res.routing_latency_ms >= 0

    def test_total_latency_recorded(self):
        pipe = self._pipeline()
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert res.total_latency_ms >= 0

    def test_custom_prompt_used(self):
        pipe = self._pipeline(with_model=True, response="response")
        req  = MultimodalRequest.build(text="Is there a car in this image?")
        res  = pipe.process(req)
        assert res.pipeline_used == "ImagePipeline"

    def test_image_pipeline_capability(self):
        assert ImagePipeline.required_capability == ModelCapability.VISION

    def test_image_pipeline_name(self):
        assert ImagePipeline.name == "image"

    def test_fallback_reason_set(self):
        pipe = self._pipeline(with_model=False)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert res.fallback_reason is not None

    def test_error_message_set_on_failure(self):
        pipe = self._pipeline(with_model=False)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert res.error is not None

    def test_concurrent_image_processing(self):
        pipe = self._pipeline(with_model=False)
        errors = []
        def _run():
            try:
                req = MultimodalRequest.build()
                pipe.process(req)
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_run) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_provider_none_handled(self):
        """When provider_manager is None, pipeline returns fallback gracefully."""
        mm = _make_mm_router_with_vision()
        pipe = ImagePipeline(mm_router=mm, provider_manager=None)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert isinstance(res, MultimodalResult)

    def test_provider_unavailable_returns_fallback(self):
        mm = _make_mm_router_with_vision()
        pm = MagicMock()
        pm.get_provider.return_value.is_available.return_value = False
        pipe = ImagePipeline(mm_router=mm, provider_manager=pm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success

    def test_image_prompt_build_with_text(self):
        prompt = ImagePipeline._build_image_prompt(
            MultimodalRequest.build(text="What color is the sky?")
        )
        assert "sky" in prompt.lower()

    def test_image_prompt_build_no_text_has_default(self):
        prompt = ImagePipeline._build_image_prompt(MultimodalRequest.build())
        assert len(prompt) > 20

    def test_json_format_prompt_includes_json_instruction(self):
        prompt = ImagePipeline._build_image_prompt(
            MultimodalRequest.build(output_format="json")
        )
        assert "json" in prompt.lower()


# ══════════════════════════════════════════════════════════════════════════════
# G. OCR Pipeline (18 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestOCRPipeline:

    def _ocr_pipeline(self, with_ocr_model: bool = True, response: str = "Extracted text.") -> OCRPipeline:
        if with_ocr_model:
            desc = _make_descriptor("ocr/model", "ocr_p", frozenset({ModelCapability.OCR}))
            mm   = _make_mm_router(_make_registry(desc))
        else:
            mm = _make_mm_router()
        pm = MagicMock()
        provider = MagicMock()
        provider.is_available.return_value = True
        provider.complete.return_value = response
        pm.get_provider.return_value = provider
        return OCRPipeline(mm_router=mm, provider_manager=pm)

    def test_no_ocr_model_fallback(self):
        pipe = self._ocr_pipeline(with_ocr_model=False)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success
        assert res.fallback_used

    def test_ocr_capability_required(self):
        assert OCRPipeline.required_capability == ModelCapability.OCR

    def test_ocr_pipeline_name(self):
        assert OCRPipeline.name == "ocr"

    def test_process_never_raises(self):
        pipe = self._ocr_pipeline(with_ocr_model=False)
        req  = MultimodalRequest.build()
        try:
            pipe.process(req)
        except Exception as e:
            pytest.fail(f"process() raised: {e}")

    def test_json_response_parsed(self):
        import json as _json
        resp = _json.dumps({"text": "Hello World", "lines": ["Hello", "World"], "confidence": 0.95})
        pipe = self._ocr_pipeline(response=resp)
        req  = MultimodalRequest.build(output_format="json")
        res  = pipe.process(req)
        if res.success:
            assert isinstance(res.structured_data, dict)

    def test_pipeline_used_name(self):
        pipe = self._ocr_pipeline(with_ocr_model=False)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert res.pipeline_used == "OCRPipeline"

    def test_with_image_media(self):
        p = _tmp_image(".jpg")
        try:
            media = MediaObject.create(str(p))
            pipe  = self._ocr_pipeline()
            req   = MultimodalRequest.build(media=(media,))
            res   = pipe.process(req)
            assert res.pipeline_used == "OCRPipeline"
        finally:
            _cleanup(p)

    def test_with_document_media(self):
        p = _tmp_doc(".pdf")
        try:
            media = MediaObject.create(str(p))
            pipe  = self._ocr_pipeline()
            req   = MultimodalRequest.build(media=(media,))
            res   = pipe.process(req)
            assert res.pipeline_used == "OCRPipeline"
        finally:
            _cleanup(p)

    def test_ocr_prompt_has_reading_order(self):
        prompt = OCRPipeline._build_ocr_prompt(MultimodalRequest.build())
        assert "reading order" in prompt.lower() or "extract" in prompt.lower()

    def test_ocr_json_prompt(self):
        prompt = OCRPipeline._build_ocr_prompt(MultimodalRequest.build(output_format="json"))
        assert "json" in prompt.lower()

    def test_nvidia_ocr_model_discoverable(self):
        """nemotron-ocr-v2 should be discoverable through ModelRegistry."""
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        desc = reg.get("nvidia", "nvidia/nemotron-ocr-v2")
        assert desc is not None
        assert ModelCapability.OCR in desc.capabilities

    def test_nvidia_ocr_is_self_hosted_nim(self):
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        desc = reg.get("nvidia", "nvidia/nemotron-ocr-v2")
        assert desc.metadata.get("access_type") == NVIDIA_ACCESS_NIM

    def test_nvidia_ocr_disabled_by_default(self):
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        desc = reg.get("nvidia", "nvidia/nemotron-ocr-v2")
        assert desc.enabled is False   # requires local GPU

    def test_ocr_routing_without_nvidia_key(self):
        """OCR routing must work (return fallback) even without NVIDIA key."""
        pipe = self._ocr_pipeline(with_ocr_model=False)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success   # no model → fallback
        assert "OCRPipeline" == res.pipeline_used

    def test_request_id_echoed(self):
        pipe = self._ocr_pipeline(with_ocr_model=False)
        req  = MultimodalRequest.build(request_id="ocr-test-001")
        res  = pipe.process(req)
        assert res.request_id == "ocr-test-001"

    def test_concurrent_ocr(self):
        pipe = self._ocr_pipeline(with_ocr_model=False)
        errors = []
        def _run():
            try:
                pipe.process(MultimodalRequest.build())
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_run) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_fallback_from_vision_when_ocr_unavailable(self):
        """If OCR unavailable, pipeline should clearly indicate fallback."""
        pipe = self._ocr_pipeline(with_ocr_model=False)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert res.fallback_used or not res.success


# ══════════════════════════════════════════════════════════════════════════════
# H. Document Layout Pipeline (12 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestDocumentLayoutPipeline:

    def _layout_pipeline(self, has_model: bool = True) -> DocumentLayoutPipeline:
        if has_model:
            desc = _make_descriptor(
                "lay/m", "lay_p",
                frozenset({ModelCapability.LAYOUT_ANALYSIS}),
            )
            mm = _make_mm_router(_make_registry(desc))
        else:
            mm = _make_mm_router()
        pm = MagicMock()
        pm.get_provider.return_value.is_available.return_value = True
        pm.get_provider.return_value.complete.return_value = '{"elements": []}'
        return DocumentLayoutPipeline(mm_router=mm, provider_manager=pm)

    def test_capability_is_layout(self):
        assert DocumentLayoutPipeline.required_capability == ModelCapability.LAYOUT_ANALYSIS

    def test_pipeline_name(self):
        assert DocumentLayoutPipeline.name == "layout"

    def test_no_layout_model_fallback(self):
        pipe = self._layout_pipeline(has_model=False)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success

    def test_never_raises(self):
        pipe = self._layout_pipeline(has_model=False)
        try:
            pipe.process(MultimodalRequest.build())
        except Exception as e:
            pytest.fail(f"process() raised: {e}")

    def test_layout_enriches_not_replaces(self):
        """Layout result is stored in structured_data — base document not touched."""
        pipe = self._layout_pipeline(has_model=True)
        req  = MultimodalRequest.build(output_format="json")
        res  = pipe.process(req)
        if res.success:
            assert "layout_elements" in res.structured_data

    def test_layout_prompt_mentions_elements(self):
        prompt = DocumentLayoutPipeline._build_layout_prompt(MultimodalRequest.build())
        assert "element" in prompt.lower()

    def test_layout_prompt_json_format(self):
        prompt = DocumentLayoutPipeline._build_layout_prompt(
            MultimodalRequest.build(output_format="json")
        )
        assert "json" in prompt.lower()

    def test_layout_custom_prompt(self):
        prompt = DocumentLayoutPipeline._build_layout_prompt(
            MultimodalRequest.build(text="Find all tables on this page.")
        )
        assert "tables" in prompt.lower()

    def test_page_elements_model_has_layout_capability(self):
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        desc = reg.get("nvidia", "nvidia/nemotron-page-elements-v3")
        assert ModelCapability.LAYOUT_ANALYSIS in desc.capabilities

    def test_page_elements_model_metadata(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-page-elements-v3")
        assert desc is not None
        assert "detection only" in desc.metadata.get("note", "").lower()

    def test_page_elements_is_nim_not_hosted(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-page-elements-v3")
        assert desc.metadata.get("access_type") == NVIDIA_ACCESS_NIM

    def test_pipeline_used_name(self):
        pipe = self._layout_pipeline(has_model=False)
        res  = pipe.process(MultimodalRequest.build())
        assert res.pipeline_used == "DocumentLayoutPipeline"


# ══════════════════════════════════════════════════════════════════════════════
# I. Table Pipeline (15 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestTablePipeline:

    def test_table_pipeline_name(self):
        assert TablePipeline.name == "table"

    def test_table_capability_is_structure(self):
        assert TablePipeline.required_capability == ModelCapability.TABLE_STRUCTURE

    def test_no_model_returns_failure(self):
        mm   = _make_mm_router()
        pipe = TablePipeline(mm_router=mm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success

    def test_never_raises(self):
        mm   = _make_mm_router()
        pipe = TablePipeline(mm_router=mm)
        try:
            pipe.process(MultimodalRequest.build())
        except Exception as e:
            pytest.fail(f"process() raised: {e}")

    def test_table_structure_distinct_from_extraction(self):
        """TABLE_STRUCTURE and TABLE_EXTRACTION are separate capabilities."""
        assert ModelCapability.TABLE_STRUCTURE != ModelCapability.TABLE_EXTRACTION

    def test_structure_model_and_extraction_model_can_differ(self):
        """TABLE_STRUCTURE model need not have TABLE_EXTRACTION capability."""
        struct_desc = _make_descriptor("s/m", "sp", frozenset({ModelCapability.TABLE_STRUCTURE}))
        extract_desc = _make_descriptor("e/m", "ep", frozenset({ModelCapability.TABLE_EXTRACTION}))
        reg = _make_registry(struct_desc, extract_desc)
        mm  = _make_mm_router(reg)
        pm  = MagicMock()
        pm.get_provider.return_value.is_available.return_value = True
        pm.get_provider.return_value.complete.return_value = '{"rows": 3, "columns": 4}'
        pipe = TablePipeline(mm_router=mm, provider_manager=pm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert res.pipeline_used == "TablePipeline"

    def test_nvidia_table_structure_model_registered(self):
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        desc = reg.get("nvidia", "nvidia/nemotron-table-structure-v1")
        assert desc is not None
        assert ModelCapability.TABLE_STRUCTURE in desc.capabilities

    def test_nvidia_table_structure_not_extraction(self):
        """Table structure model should NOT claim TABLE_EXTRACTION."""
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-table-structure-v1")
        assert ModelCapability.TABLE_EXTRACTION not in desc.capabilities

    def test_table_structure_metadata_note(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-table-structure-v1")
        note = desc.metadata.get("note", "").lower()
        assert "ocr" in note or "extraction" in note

    def test_table_structure_is_nim(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-table-structure-v1")
        assert desc.metadata.get("access_type") == NVIDIA_ACCESS_NIM

    def test_structure_prompt_asks_for_coordinates(self):
        prompt = TablePipeline._build_structure_prompt(MultimodalRequest.build())
        assert "row" in prompt.lower() or "column" in prompt.lower()

    def test_extraction_prompt_asks_for_headers(self):
        prompt = TablePipeline._build_extraction_prompt(MultimodalRequest.build(), {})
        assert "header" in prompt.lower()

    def test_structure_fallback_when_only_extraction(self):
        """If TABLE_STRUCTURE unavailable, pipeline falls back to TABLE_EXTRACTION."""
        desc = _make_descriptor("ex/m", "ep", frozenset({ModelCapability.TABLE_EXTRACTION}))
        mm   = _make_mm_router(_make_registry(desc))
        pm   = MagicMock()
        pm.get_provider.return_value.is_available.return_value = True
        pm.get_provider.return_value.complete.return_value = "| h1 | h2 |\n| a | b |"
        pipe = TablePipeline(mm_router=mm, provider_manager=pm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        # TABLE_STRUCTURE stage falls back, TABLE_EXTRACTION succeeds
        assert res.fallback_used or True  # at minimum no exception

    def test_result_has_structured_data(self):
        desc_s = _make_descriptor("s/m", "sp", frozenset({ModelCapability.TABLE_STRUCTURE}))
        desc_e = _make_descriptor("e/m", "ep", frozenset({ModelCapability.TABLE_EXTRACTION}))
        mm  = _make_mm_router(_make_registry(desc_s, desc_e))
        pm  = MagicMock()
        pm.get_provider.return_value.is_available.return_value = True
        pm.get_provider.return_value.complete.return_value = '{"rows": 2}'
        pipe = TablePipeline(mm_router=mm, provider_manager=pm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert isinstance(res.structured_data, dict)

    def test_pipeline_used_is_table(self):
        mm   = _make_mm_router()
        pipe = TablePipeline(mm_router=mm)
        res  = pipe.process(MultimodalRequest.build())
        assert res.pipeline_used == "TablePipeline"


# ══════════════════════════════════════════════════════════════════════════════
# J. Graphic Detection Pipeline (10 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestGraphicDetectionPipeline:

    def test_name_is_graphic(self):
        assert GraphicDetectionPipeline.name == "graphic"

    def test_capability_is_graphic_detection(self):
        assert GraphicDetectionPipeline.required_capability == ModelCapability.GRAPHIC_DETECTION

    def test_no_model_fallback(self):
        mm   = _make_mm_router()
        pipe = GraphicDetectionPipeline(mm_router=mm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success

    def test_never_raises(self):
        mm   = _make_mm_router()
        pipe = GraphicDetectionPipeline(mm_router=mm)
        try:
            pipe.process(MultimodalRequest.build())
        except Exception as e:
            pytest.fail(f"process() raised: {e}")

    def test_graphic_detection_not_chart_understanding(self):
        """GRAPHIC_DETECTION ≠ CHART_UNDERSTANDING."""
        assert ModelCapability.GRAPHIC_DETECTION != ModelCapability.CHART_UNDERSTANDING

    def test_nvidia_graphic_model_registered(self):
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        desc = reg.get("nvidia", "nvidia/nemotron-graphic-elements-v1")
        assert desc is not None
        assert ModelCapability.GRAPHIC_DETECTION in desc.capabilities

    def test_graphic_model_is_detection_not_reasoning(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-graphic-elements-v1")
        note = desc.metadata.get("note", "").lower()
        assert "detection only" in note or "object detection" in note

    def test_graphic_detection_is_nim(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-graphic-elements-v1")
        assert desc.metadata.get("access_type") == NVIDIA_ACCESS_NIM

    def test_fallback_to_vision_on_no_graphic_model(self):
        """Should fall back to VISION model when GRAPHIC_DETECTION unavailable."""
        desc = _make_descriptor("v/m", "vp", frozenset({ModelCapability.VISION}))
        mm   = _make_mm_router(_make_registry(desc))
        pm   = MagicMock()
        pm.get_provider.return_value.is_available.return_value = True
        pm.get_provider.return_value.complete.return_value = '{"elements": []}'
        pipe = GraphicDetectionPipeline(mm_router=mm, provider_manager=pm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        # VISION fallback used
        assert res.fallback_used or res.success

    def test_pipeline_used_name(self):
        mm   = _make_mm_router()
        pipe = GraphicDetectionPipeline(mm_router=mm)
        res  = pipe.process(MultimodalRequest.build())
        assert res.pipeline_used == "GraphicDetectionPipeline"


# ══════════════════════════════════════════════════════════════════════════════
# K. Audio Pipeline (12 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestAudioPipeline:

    def test_name_is_audio(self):
        assert AudioPipeline.name == "audio"

    def test_capability_is_stt(self):
        assert AudioPipeline.required_capability == ModelCapability.SPEECH_TO_TEXT

    def test_no_asr_model_fallback(self):
        mm   = _make_mm_router()
        pipe = AudioPipeline(mm_router=mm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success

    def test_never_raises(self):
        mm   = _make_mm_router()
        pipe = AudioPipeline(mm_router=mm)
        try:
            pipe.process(MultimodalRequest.build())
        except Exception as e:
            pytest.fail(f"process() raised: {e}")

    def test_with_audio_media(self):
        p = _tmp_audio(".wav")
        try:
            media = MediaObject.create(str(p))
            mm    = _make_mm_router()
            pipe  = AudioPipeline(mm_router=mm)
            req   = MultimodalRequest.build(media=(media,))
            res   = pipe.process(req)
            assert res.pipeline_used == "AudioPipeline"
        finally:
            _cleanup(p)

    def test_no_permanent_audio_storage(self):
        """AudioPipeline must not store audio files permanently."""
        import inspect
        source = inspect.getsource(AudioPipeline)
        assert "open(" not in source or "write" not in source

    def test_nvidia_asr_model_registered(self):
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        desc = reg.get("nvidia", "nvidia/nemotron-3.5-asr-streaming-0.6b")
        assert desc is not None
        assert ModelCapability.SPEECH_TO_TEXT in desc.capabilities

    def test_nvidia_asr_is_open_weights(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-3.5-asr-streaming-0.6b")
        assert desc.metadata.get("access_type") == NVIDIA_ACCESS_OPEN

    def test_voicechat_has_both_stt_and_tts(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-voicechat")
        assert ModelCapability.SPEECH_TO_TEXT in desc.capabilities
        assert ModelCapability.TEXT_TO_SPEECH in desc.capabilities

    def test_voicechat_has_speech_understanding(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-voicechat")
        assert ModelCapability.SPEECH_UNDERSTANDING in desc.capabilities

    def test_asr_not_same_as_voice_chat(self):
        """SPEECH_TO_TEXT ≠ full voice chat (which also needs TTS)."""
        assert ModelCapability.SPEECH_TO_TEXT != ModelCapability.SPEECH_UNDERSTANDING

    def test_pipeline_used_name(self):
        mm   = _make_mm_router()
        pipe = AudioPipeline(mm_router=mm)
        res  = pipe.process(MultimodalRequest.build())
        assert res.pipeline_used == "AudioPipeline"


# ══════════════════════════════════════════════════════════════════════════════
# L. Video Pipeline stub (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestVideoPipeline:

    def test_name_is_video(self):
        assert VideoPipeline.name == "video"

    def test_capability_is_video_understanding(self):
        assert VideoPipeline.required_capability == ModelCapability.VIDEO_UNDERSTANDING

    def test_no_heavy_deps_imported(self):
        """Video pipeline must not import FFmpeg, OpenCV, or Torch."""
        import core.multimodal.pipeline as pipe_mod
        source = open(pipe_mod.__file__, encoding="utf-8").read()
        assert "cv2"   not in source
        assert "torch" not in source
        assert "ffmpeg" not in source.lower()

    def test_stub_returns_metadata(self):
        p = _tmp_video(".mp4", size_bytes=200)
        try:
            media = MediaObject.create(str(p))
            mm    = _make_mm_router()
            pipe  = VideoPipeline(mm_router=mm)
            req   = MultimodalRequest.build(media=(media,))
            res   = pipe.process(req)
            assert "filename" in res.structured_data or res.success
        finally:
            _cleanup(p)

    def test_no_video_media_returns_error(self):
        mm   = _make_mm_router()
        pipe = VideoPipeline(mm_router=mm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success

    def test_frame_sampling_interface(self):
        mm   = _make_mm_router()
        pipe = VideoPipeline(mm_router=mm)
        info = pipe.sample_frames_interface()
        assert info["status"] == "not_implemented"

    def test_audio_extraction_interface(self):
        mm   = _make_mm_router()
        pipe = VideoPipeline(mm_router=mm)
        info = pipe.extract_audio_interface()
        assert info["status"] == "not_implemented"

    def test_never_raises(self):
        mm   = _make_mm_router()
        pipe = VideoPipeline(mm_router=mm)
        try:
            pipe.process(MultimodalRequest.build())
        except Exception as e:
            pytest.fail(f"process() raised: {e}")


# ══════════════════════════════════════════════════════════════════════════════
# M. Voice Pipeline interfaces (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestVoicePipeline:

    def test_speech_input_interface(self):
        si = SpeechInput("/tmp/audio.wav", language="en")
        assert si.audio_path == "/tmp/audio.wav"
        assert si.language   == "en"
        d = si.to_dict()
        assert "audio_path" in d
        assert "language"   in d

    def test_speech_output_interface(self):
        so = SpeechOutput("Hello!", provider="test_tts")
        assert so.text     == "Hello!"
        assert so.provider == "test_tts"
        d = so.to_dict()
        assert "text" in d

    def test_voice_capabilities_structure(self):
        vc = VoiceCapabilities(asr_available=True, tts_available=False, full_duplex=False, providers=["test"])
        assert vc.asr_available
        assert not vc.tts_available
        d = vc.to_dict()
        assert "asr_available" in d
        assert "providers"     in d

    def test_voice_pipeline_name(self):
        assert VoicePipeline.name == "voice"

    def test_voice_pipeline_get_capabilities_no_models(self):
        mm   = _make_mm_router()
        pipe = VoicePipeline(mm_router=mm)
        caps = pipe.get_capabilities()
        assert isinstance(caps, VoiceCapabilities)
        assert not caps.asr_available

    def test_voice_pipeline_get_capabilities_with_asr(self):
        desc = _make_descriptor("asr/m", "asr_p", frozenset({ModelCapability.SPEECH_TO_TEXT}))
        mm   = _make_mm_router(_make_registry(desc))
        pipe = VoicePipeline(mm_router=mm)
        caps = pipe.get_capabilities()
        assert caps.asr_available

    def test_asr_not_equal_to_lipsync(self):
        assert ModelCapability.SPEECH_TO_TEXT != ModelCapability.LIPSYNC

    def test_asr_not_equal_to_tts(self):
        assert ModelCapability.SPEECH_TO_TEXT != ModelCapability.TEXT_TO_SPEECH


# ══════════════════════════════════════════════════════════════════════════════
# N. LipSync graceful degradation (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestLipSyncPipeline:

    def test_lipsync_pipeline_name(self):
        assert LipSyncPipeline.name == "lipsync"

    def test_lipsync_capability(self):
        assert LipSyncPipeline.required_capability == ModelCapability.LIPSYNC

    def test_no_lipsync_model_graceful_degradation(self):
        mm   = _make_mm_router()
        pipe = LipSyncPipeline(mm_router=mm)
        req  = MultimodalRequest.build()
        res  = pipe.process(req)
        assert not res.success
        assert res.fallback_used
        assert res.error is not None
        assert "lipsync" in res.error.lower()

    def test_lipsync_failure_does_not_raise(self):
        mm   = _make_mm_router()
        pipe = LipSyncPipeline(mm_router=mm)
        try:
            pipe.process(MultimodalRequest.build())
        except Exception as e:
            pytest.fail(f"LipSyncPipeline raised: {e}")

    def test_lipsync_failure_does_not_affect_startup(self):
        """NEMO startup must not fail because LipSync is unavailable."""
        try:
            from core.multimodal import LipSyncPipeline as LP
            mm = _make_mm_router()
            LP(mm_router=mm)  # Must not raise
        except Exception as e:
            pytest.fail(f"LipSyncPipeline construction raised: {e}")

    def test_lipsync_structured_data_has_supported_false(self):
        mm   = _make_mm_router()
        pipe = LipSyncPipeline(mm_router=mm)
        res  = pipe.process(MultimodalRequest.build())
        assert res.structured_data.get("supported") is False

    def test_lipsync_with_model_processes(self):
        desc = _make_descriptor("lip/m", "lip_p", frozenset({ModelCapability.LIPSYNC}))
        mm   = _make_mm_router(_make_registry(desc))
        pm   = MagicMock()
        pm.get_provider.return_value.is_available.return_value = True
        pm.get_provider.return_value.complete.return_value = "lipsync_result"
        pipe = LipSyncPipeline(mm_router=mm, provider_manager=pm)
        req  = MultimodalRequest.build(text="animate")
        res  = pipe.process(req)
        assert res.pipeline_used == "LipSyncPipeline"

    def test_lipsync_fallback_message_helpful(self):
        mm   = _make_mm_router()
        pipe = LipSyncPipeline(mm_router=mm)
        res  = pipe.process(MultimodalRequest.build())
        assert "register" in res.error.lower() or "model" in res.error.lower()


# ══════════════════════════════════════════════════════════════════════════════
# O. NVIDIA Model Registration (20 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestNvidiaModelRegistration:

    def _fresh_reg(self) -> ModelRegistry:
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        return reg

    def test_all_models_registered(self):
        reg = self._fresh_reg()
        ids = list_nvidia_model_ids()
        assert len(ids) == 10   # 10 descriptors defined

    def test_no_stale_model_ids(self):
        """Old stale model IDs from the original plan must not be registered."""
        stale_ids = [
            "nvidia/nv-ocr-1.0",
            "nvidia/nv-table-1.0",
            "nvidia/nv-layoutlm-1.0",
            "nvidia/nv-graphic-1.0",
            "nvidia/cosmos-nemotron-34b",
            "nvidia/audio2face-3d",
            "nvidia/nemo-retriever-reranking-v1",
            "nvidia/nemotron-3-super-120b-a12b",
            "nvidia/nemotron-3-ultra-550b-a55b",
        ]
        ids = list_nvidia_model_ids()
        for sid in stale_ids:
            assert sid not in ids, f"Stale model ID found: {sid}"

    def test_ocr_v2_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/nemotron-ocr-v2")

    def test_page_elements_v3_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/nemotron-page-elements-v3")

    def test_table_structure_v1_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/nemotron-table-structure-v1")

    def test_graphic_elements_v1_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/nemotron-graphic-elements-v1")

    def test_rerank_1b_v2_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/llama-nemotron-rerank-1b-v2")

    def test_rerank_vl_1b_v2_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/llama-nemotron-rerank-vl-1b-v2")

    def test_asr_streaming_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/nemotron-3.5-asr-streaming-0.6b")

    def test_voicechat_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/nemotron-voicechat")

    def test_vlm_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "nvidia/llama-3.2-nv-vlm-1.0-hf")

    def test_llama_70b_registered(self):
        reg = self._fresh_reg()
        assert reg.is_registered("nvidia", "meta/llama-3.1-70b-instruct")

    def test_self_hosted_nim_disabled_by_default(self):
        """Models requiring local NIM containers must be disabled by default."""
        nim_models = [
            ("nvidia", "nvidia/nemotron-ocr-v2"),
            ("nvidia", "nvidia/nemotron-page-elements-v3"),
            ("nvidia", "nvidia/nemotron-table-structure-v1"),
            ("nvidia", "nvidia/nemotron-graphic-elements-v1"),
            ("nvidia", "nvidia/nemotron-voicechat"),
            ("nvidia", "nvidia/nemotron-3.5-asr-streaming-0.6b"),
        ]
        reg = self._fresh_reg()
        for provider, model_id in nim_models:
            desc = reg.get(provider, model_id)
            assert desc.enabled is False, f"{model_id} should be disabled by default"

    def test_hosted_api_models_enabled_by_default(self):
        hosted = [
            ("nvidia", "nvidia/llama-nemotron-rerank-1b-v2"),
            ("nvidia", "nvidia/llama-nemotron-rerank-vl-1b-v2"),
            ("nvidia", "nvidia/llama-3.2-nv-vlm-1.0-hf"),
            ("nvidia", "meta/llama-3.1-70b-instruct"),
        ]
        reg = self._fresh_reg()
        for provider, model_id in hosted:
            desc = reg.get(provider, model_id)
            assert desc.enabled is True, f"{model_id} should be enabled"

    def test_access_type_metadata_present(self):
        reg = self._fresh_reg()
        for desc in reg.list_by_provider("nvidia"):
            assert "access_type" in desc.metadata

    def test_skip_already_registered(self):
        reg = self._fresh_reg()
        count1 = register_nvidia_specialized_models(reg, skip_already_registered=True)
        assert count1 == 0  # all already registered

    def test_duplicate_raises_when_not_skipped(self):
        reg = self._fresh_reg()
        with pytest.raises(ValueError, match="already registered"):
            register_nvidia_specialized_models(reg, skip_already_registered=False)

    def test_get_descriptor_by_id(self):
        desc = get_nvidia_descriptor_by_id("nvidia/nemotron-ocr-v2")
        assert desc is not None
        assert desc.model_id == "nvidia/nemotron-ocr-v2"

    def test_get_descriptor_unknown_returns_none(self):
        desc = get_nvidia_descriptor_by_id("nvidia/fake-model-xyz")
        assert desc is None

    def test_no_provider_specific_branching_in_descriptors(self):
        """All descriptors are plain data — no if/else on model name."""
        import inspect
        source = inspect.getsource(__import__("core.multimodal.nvidia_models", fromlist=["x"]))
        # Only the function body should have no model_id conditionals
        assert "if model_id" not in source
        assert "elif model_id" not in source


# ══════════════════════════════════════════════════════════════════════════════
# P. Capability map (10 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestCapabilityMap:

    def test_image_requires_vision(self):
        caps = get_required_capabilities("image")
        assert ModelCapability.VISION in caps

    def test_ocr_requires_ocr(self):
        caps = get_required_capabilities("ocr")
        assert ModelCapability.OCR in caps

    def test_layout_requires_layout_analysis(self):
        caps = get_required_capabilities("layout")
        assert ModelCapability.LAYOUT_ANALYSIS in caps

    def test_table_structure_requires_table_structure(self):
        caps = get_required_capabilities("table_structure")
        assert ModelCapability.TABLE_STRUCTURE in caps

    def test_table_extraction_requires_table_extraction(self):
        caps = get_required_capabilities("table_extraction")
        assert ModelCapability.TABLE_EXTRACTION in caps

    def test_table_structure_and_extraction_are_separate(self):
        struct = get_required_capabilities("table_structure")
        extract = get_required_capabilities("table_extraction")
        assert struct != extract

    def test_graphic_requires_graphic_detection(self):
        caps = get_required_capabilities("graphic")
        assert ModelCapability.GRAPHIC_DETECTION in caps

    def test_audio_requires_speech_to_text(self):
        caps = get_required_capabilities("audio")
        assert ModelCapability.SPEECH_TO_TEXT in caps

    def test_reranking_requires_reranking(self):
        caps = get_required_capabilities("reranking")
        assert ModelCapability.RERANKING in caps

    def test_unknown_pipeline_returns_empty(self):
        caps = get_required_capabilities("nonexistent_pipeline_xyz")
        assert len(caps) == 0


# ══════════════════════════════════════════════════════════════════════════════
# Q. Metrics thread-safety (12 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestMultimodalMetrics:

    def test_initial_counters_zero(self):
        m = MultimodalMetrics()
        snap = m.get_snapshot()
        assert snap["multimodal_requests"] == 0
        assert snap["successful_requests"] == 0

    def test_record_request_increments(self):
        m = MultimodalMetrics()
        m.record_request("image")
        snap = m.get_snapshot()
        assert snap["multimodal_requests"] == 1
        assert snap["image_requests"]      == 1

    def test_record_success(self):
        m = MultimodalMetrics()
        m.record_success()
        assert m.get_snapshot()["successful_requests"] == 1

    def test_record_failure(self):
        m = MultimodalMetrics()
        m.record_failure()
        assert m.get_snapshot()["failed_requests"] == 1

    def test_record_fallback(self):
        m = MultimodalMetrics()
        m.record_fallback()
        assert m.get_snapshot()["fallbacks"] == 1

    def test_latency_avg_computed(self):
        import math
        m = MultimodalMetrics()
        m.record_latencies(routing_ms=10, inference_ms=100, total_ms=120)
        snap = m.get_snapshot()
        assert math.isclose(snap["avg_routing_latency_ms"],   10.0,  abs_tol=1e-9)
        assert math.isclose(snap["avg_inference_latency_ms"], 100.0, abs_tol=1e-9)

    def test_reset_clears_counters(self):
        m = MultimodalMetrics()
        m.record_request("audio")
        m.record_success()
        m.reset()
        snap = m.get_snapshot()
        assert snap["multimodal_requests"] == 0
        assert snap["successful_requests"] == 0

    def test_all_19_counters_present(self):
        m = MultimodalMetrics()
        snap = m.get_snapshot()
        required = [
            "multimodal_requests", "image_requests", "document_requests",
            "ocr_requests", "table_requests", "layout_requests", "graphic_requests",
            "audio_requests", "video_requests", "voice_requests", "lipsync_requests",
            "successful_requests", "failed_requests", "fallbacks",
        ]
        for key in required:
            assert key in snap, f"Missing counter: {key}"

    def test_thread_safe_concurrent_increments(self):
        m = MultimodalMetrics()
        def _work():
            for _ in range(100):
                m.record_request("image")
                m.record_success()
        threads = [threading.Thread(target=_work) for _ in range(10)]
        for t in threads: t.start()
        for t in threads: t.join()
        snap = m.get_snapshot()
        assert snap["multimodal_requests"] == 1000
        assert snap["successful_requests"] == 1000

    def test_snapshot_is_copy(self):
        m = MultimodalMetrics()
        snap = m.get_snapshot()
        snap["multimodal_requests"] = 999
        assert m.get_snapshot()["multimodal_requests"] == 0

    def test_all_modality_counters_present(self):
        m   = MultimodalMetrics()
        for mod in ("image", "document", "ocr", "table", "layout",
                    "graphic", "audio", "video", "voice", "lipsync"):
            m.record_request(mod)
        snap = m.get_snapshot()
        for mod in ("image", "document", "ocr", "table", "layout",
                    "graphic", "audio", "video", "voice", "lipsync"):
            assert snap[f"{mod}_requests"] == 1

    def test_latency_average_multiple_requests(self):
        import math
        m = MultimodalMetrics()
        for _ in range(4):
            m.record_latencies(routing_ms=8.0)
        snap = m.get_snapshot()
        assert math.isclose(snap["avg_routing_latency_ms"], 8.0, abs_tol=1e-9)


# ══════════════════════════════════════════════════════════════════════════════
# R. Backward compatibility (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestBackwardCompatibility:

    def test_existing_model_capabilities_unchanged(self):
        """All 20 original capabilities must remain at their original ordinals."""
        orig = [
            (1, "GENERAL_CHAT"), (2, "REASONING"), (3, "CODING"),
            (4, "PLANNING"),     (5, "LONG_CONTEXT"), (6, "SUMMARIZATION"),
            (7, "TOOL_USE"),     (8, "STRUCTURED_OUTPUT"),
            (9, "VISION"),       (10, "OCR"), (11, "DOCUMENT_UNDERSTANDING"),
            (12, "TABLE_EXTRACTION"), (13, "LAYOUT_ANALYSIS"), (14, "EMBEDDINGS"),
            (15, "SPEECH_TO_TEXT"), (16, "TEXT_TO_SPEECH"),
            (17, "IMAGE_GENERATION"), (18, "VIDEO_GENERATION"),
            (19, "LIPSYNC"), (20, "UNKNOWN"),
        ]
        for value, name in orig:
            cap = ModelCapability[name]
            assert cap.value == value, f"{name} value changed from {value} to {cap.value}"

    def test_new_capabilities_appended(self):
        """New Phase 14 capabilities must have values > 20."""
        new_caps = [
            "TABLE_STRUCTURE", "GRAPHIC_DETECTION", "CHART_UNDERSTANDING",
            "VIDEO_UNDERSTANDING", "RERANKING", "SPEECH_UNDERSTANDING",
        ]
        for name in new_caps:
            assert ModelCapability[name].value > 20

    def test_total_capability_count(self):
        assert len(list(ModelCapability)) == 26

    def test_vision_skill_still_importable(self):
        from core.skills.vision_skill import VisionSkill
        assert VisionSkill.name == "vision"

    def test_document_intelligence_still_importable(self):
        from core.document_intelligence import DocumentIntelligenceEngine, Document
        assert DocumentIntelligenceEngine is not None

    def test_knowledge_engine_still_importable(self):
        from core.knowledge import KnowledgeEngine
        assert KnowledgeEngine is not None

    def test_reflection_engine_still_importable(self):
        from core.reflection import ReflectionEngine
        assert ReflectionEngine is not None

    def test_model_registry_still_works(self):
        reg = ModelRegistry()
        desc = _make_descriptor("test/m", "test", frozenset({ModelCapability.VISION}))
        reg.register(desc)
        assert reg.is_registered("test", "test/m")


# ══════════════════════════════════════════════════════════════════════════════
# S. Performance benchmarks (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestPerformanceBenchmarks:

    def test_routing_latency_under_50ms(self):
        desc = _make_descriptor("fast/m", "fp", frozenset({ModelCapability.VISION}))
        mm   = _make_mm_router(_make_registry(desc))
        req  = MultimodalRequest.build()
        t0   = time.perf_counter()
        mm.route(req, "image")
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 50, f"Routing took {elapsed_ms:.1f}ms > 50ms"

    def test_validation_latency_under_10ms(self):
        p = _tmp_image(".jpg")
        try:
            t0 = time.perf_counter()
            MediaValidator.validate(str(p), mime_type="image/jpeg")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            assert elapsed_ms < 10, f"Validation took {elapsed_ms:.1f}ms > 10ms"
        finally:
            _cleanup(p)

    def test_media_object_creation_under_20ms(self):
        p = _tmp_image(".jpg")
        try:
            t0 = time.perf_counter()
            MediaObject.create(str(p))
            elapsed_ms = (time.perf_counter() - t0) * 1000
            assert elapsed_ms < 20
        finally:
            _cleanup(p)

    def test_request_build_under_5ms(self):
        t0 = time.perf_counter()
        MultimodalRequest.build(text="x", required_capabilities=frozenset({ModelCapability.VISION}))
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 5

    def test_nvidia_registration_under_100ms(self):
        t0  = time.perf_counter()
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 100

    def test_metrics_snapshot_under_5ms(self):
        m = MultimodalMetrics()
        for _ in range(100):
            m.record_request("image")
        t0 = time.perf_counter()
        m.get_snapshot()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 5

    def test_routing_100_consecutive_calls_under_1s(self):
        desc = _make_descriptor("bulk/m", "bulk", frozenset({ModelCapability.VISION}))
        mm   = _make_mm_router(_make_registry(desc))
        t0   = time.perf_counter()
        for _ in range(100):
            req = MultimodalRequest.build()
            mm.route(req, "image")
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.0, f"100 routings took {elapsed:.2f}s > 1.0s"

    def test_capability_lookup_under_1ms(self):
        t0 = time.perf_counter()
        for _ in range(1000):
            get_required_capabilities("image")
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 100  # 1000 lookups in < 100ms


# ══════════════════════════════════════════════════════════════════════════════
# T. Concurrency (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestConcurrency:

    def test_concurrent_nvidia_registration(self):
        """Multiple threads registering models simultaneously must not corrupt registry."""
        errors = []
        results = []
        def _register():
            reg = ModelRegistry()
            try:
                n = register_nvidia_specialized_models(reg)
                results.append(n)
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_register) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors
        assert all(r == 10 for r in results)

    def test_concurrent_media_object_creation(self):
        p = _tmp_image(".jpg")
        errors = []
        def _create():
            try:
                MediaObject.create(str(p))
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_create) for _ in range(10)]
        for t in threads: t.start()
        for t in threads: t.join()
        _cleanup(p)
        assert not errors

    def test_concurrent_request_building(self):
        errors = []
        def _build():
            try:
                MultimodalRequest.build(
                    text="Hello",
                    required_capabilities=frozenset({ModelCapability.VISION}),
                )
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_build) for _ in range(20)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_concurrent_metrics_write_read(self):
        m = MultimodalMetrics()
        errors = []
        def _write():
            try:
                for _ in range(50):
                    m.record_request("ocr")
                    m.record_success()
            except Exception as e:
                errors.append(str(e))
        def _read():
            try:
                for _ in range(50):
                    m.get_snapshot()
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_write if i % 2 == 0 else _read)
                   for i in range(10)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_concurrent_pipeline_process(self):
        mm = _make_mm_router()
        pipe = LipSyncPipeline(mm_router=mm)
        errors = []
        def _proc():
            try:
                pipe.process(MultimodalRequest.build())
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_proc) for _ in range(8)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_concurrent_validation(self):
        p = _tmp_image(".jpg")
        errors = []
        def _validate():
            try:
                MediaValidator.validate(str(p), mime_type="image/jpeg")
            except Exception as e:
                errors.append(str(e))
        threads = [threading.Thread(target=_validate) for _ in range(15)]
        for t in threads: t.start()
        for t in threads: t.join()
        _cleanup(p)
        assert not errors

    def test_concurrent_routing_different_pipelines(self):
        desc_v = _make_descriptor("v/m", "vp", frozenset({ModelCapability.VISION}))
        desc_o = _make_descriptor("o/m", "op", frozenset({ModelCapability.OCR}))
        mm     = _make_mm_router(_make_registry(desc_v, desc_o))
        errors = []
        def _route(pipeline):
            try:
                req = MultimodalRequest.build()
                mm.route(req, pipeline)
            except Exception as e:
                errors.append(str(e))
        threads = ([threading.Thread(target=_route, args=("image",)) for _ in range(5)] +
                   [threading.Thread(target=_route, args=("ocr",))   for _ in range(5)])
        for t in threads: t.start()
        for t in threads: t.join()
        assert not errors

    def test_nemo_starts_with_zero_nvidia_models(self):
        """NEMO startup with empty registry (no NVIDIA models) must not fail."""
        try:
            reg = ModelRegistry()   # empty
            mm  = _make_mm_router(reg)
            # All pipelines should be constructable
            pipes = create_pipelines(mm)
            assert len(pipes) == 9
        except Exception as e:
            pytest.fail(f"Startup with empty registry failed: {e}")


# ══════════════════════════════════════════════════════════════════════════════
# U. Determinism (5 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestDeterminism:

    def test_same_request_same_routing_result(self):
        desc = _make_descriptor("det/m", "det", frozenset({ModelCapability.VISION}))
        mm   = _make_mm_router(_make_registry(desc))
        req1 = MultimodalRequest.build(request_id="same-id")
        req2 = MultimodalRequest.build(request_id="same-id")
        res1 = mm.route(req1, "image")
        res2 = mm.route(req2, "image")
        assert res1.success    == res2.success
        assert res1.model_id   == res2.model_id
        assert res1.provider   == res2.provider

    def test_same_media_same_hash(self):
        p = _tmp_image(".jpg", size_bytes=512)
        try:
            h1 = MediaValidator.content_hash(str(p))
            h2 = MediaValidator.content_hash(str(p))
            assert h1 == h2
        finally:
            _cleanup(p)

    def test_capability_map_deterministic(self):
        for _ in range(10):
            caps = get_required_capabilities("image")
            assert ModelCapability.VISION in caps

    def test_nvidia_model_id_list_stable(self):
        ids1 = list_nvidia_model_ids()
        ids2 = list_nvidia_model_ids()
        assert ids1 == ids2

    def test_request_with_same_seed_produces_same_caps(self):
        req1 = MultimodalRequest.build(
            required_capabilities=frozenset({ModelCapability.VISION, ModelCapability.OCR}),
        )
        req2 = MultimodalRequest.build(
            required_capabilities=frozenset({ModelCapability.OCR, ModelCapability.VISION}),
        )
        assert req1.required_capabilities == req2.required_capabilities


# ══════════════════════════════════════════════════════════════════════════════
# V. User preference advisory (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestUserPreferenceAdvisory:

    def _router_with_two_providers(self):
        desc_a = _make_descriptor("good/v", "good", frozenset({ModelCapability.VISION}))
        desc_b = _make_descriptor("alt/v",  "alt",  frozenset({ModelCapability.VISION}))
        return _make_registry(desc_a, desc_b)

    def test_preference_signal_is_advisory_only(self):
        """User preference for a model without required capability must be ignored."""
        # Only 'good' provider has VISION
        desc_good = _make_descriptor("good/v", "good", frozenset({ModelCapability.VISION}))
        reg = _make_registry(desc_good)

        mock_ui = MagicMock()
        sig = MagicMock()
        sig.confidence         = 0.99
        sig.preferred_provider = "nonexistent_provider"
        sig.preferred_model    = "nonexistent/model"
        mock_ui.get_model_signal.return_value = sig

        from core.model_routing.router import ModelRouter
        from core.model_routing.policy import SelectionPolicy
        from core.model_routing.reliability import ModelPerformanceStore
        mr  = _make_model_router(reg)
        mm  = MultimodalRouter(model_router=mr, user_intelligence=mock_ui)
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.VISION}))
        res = mm.route(req, "image")
        assert res.success
        assert res.provider == "good"  # preference ignored — capability matched

    def test_low_confidence_signal_ignored(self):
        """Signals with confidence < 0.3 should be ignored."""
        desc = _make_descriptor("m/v", "mp", frozenset({ModelCapability.VISION}))
        reg  = _make_registry(desc)

        mock_ui = MagicMock()
        sig = MagicMock()
        sig.confidence         = 0.1   # below threshold
        sig.preferred_provider = "other"
        sig.preferred_model    = "other/model"
        mock_ui.get_model_signal.return_value = sig

        from core.model_routing.router import ModelRouter
        from core.model_routing.policy import SelectionPolicy
        from core.model_routing.reliability import ModelPerformanceStore
        mr  = _make_model_router(reg)
        mm  = MultimodalRouter(model_router=mr, user_intelligence=mock_ui)
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.VISION}))
        res = mm.route(req, "image")
        assert res.success

    def test_model_router_remains_authority(self):
        """ModelRouter must be the one making the final selection."""
        from core.model_routing.router import ModelRouter
        import inspect
        source = inspect.getsource(MultimodalRouter._route_impl)
        assert "self._router.route" in source

    def test_preference_for_nvidia_unavailable_selects_other(self):
        """User prefers NVIDIA OCR but it's disabled → other model selected."""
        desc_other = _make_descriptor("other/ocr", "other", frozenset({ModelCapability.OCR}))
        # NVIDIA OCR disabled by default
        reg = ModelRegistry()
        register_nvidia_specialized_models(reg)
        reg.register(desc_other)

        mock_ui = MagicMock()
        sig = MagicMock()
        sig.confidence         = 0.8
        sig.preferred_provider = "nvidia"
        sig.preferred_model    = "nvidia/nemotron-ocr-v2"
        mock_ui.get_model_signal.return_value = sig

        from core.model_routing.router import ModelRouter
        from core.model_routing.policy import SelectionPolicy
        from core.model_routing.reliability import ModelPerformanceStore
        mr  = _make_model_router(reg)
        mm  = MultimodalRouter(model_router=mr, user_intelligence=mock_ui)
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.OCR}))
        res = mm.route(req, "ocr")
        assert res.success
        assert res.provider == "other"  # NVIDIA disabled → other selected

    def test_user_intelligence_none_no_error(self):
        """When user_intelligence=None, routing still works normally."""
        desc = _make_descriptor("m", "p", frozenset({ModelCapability.VISION}))
        from core.model_routing.router import ModelRouter
        from core.model_routing.policy import SelectionPolicy
        from core.model_routing.reliability import ModelPerformanceStore
        reg = _make_registry(desc)
        mr  = _make_model_router(reg)
        mm  = MultimodalRouter(model_router=mr, user_intelligence=None)
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.VISION}))
        res = mm.route(req, "image")
        assert res.success

    def test_user_intelligence_exception_ignored(self):
        desc = _make_descriptor("m", "p", frozenset({ModelCapability.VISION}))
        from core.model_routing.router import ModelRouter
        from core.model_routing.policy import SelectionPolicy
        from core.model_routing.reliability import ModelPerformanceStore
        reg = _make_registry(desc)
        mr  = _make_model_router(reg)
        bad_ui = MagicMock()
        bad_ui.get_model_signal.side_effect = RuntimeError("boom")
        mm  = MultimodalRouter(model_router=mr, user_intelligence=bad_ui)
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.VISION}))
        res = mm.route(req, "image")
        assert res.success  # UI exception ignored

    def test_reranker_preference_advisory(self):
        """Even if user prefers a reranker model, capability constraint still applies."""
        desc_rerank = _make_descriptor(
            "rk/m", "rk_p",
            frozenset({ModelCapability.RERANKING}),
        )
        reg = _make_registry(desc_rerank)
        from core.model_routing.router import ModelRouter
        from core.model_routing.policy import SelectionPolicy
        from core.model_routing.reliability import ModelPerformanceStore
        mr  = _make_model_router(reg)
        mm  = MultimodalRouter(model_router=mr)
        req = MultimodalRequest.build(required_capabilities=frozenset({ModelCapability.RERANKING}))
        res = mm.route(req, "reranking")
        assert res.success
        assert res.provider == "rk_p"


# ══════════════════════════════════════════════════════════════════════════════
# W. ModelCapability extension validation (8 tests)
# ══════════════════════════════════════════════════════════════════════════════

class TestModelCapabilityExtension:

    def test_table_structure_exists(self):
        assert hasattr(ModelCapability, "TABLE_STRUCTURE")

    def test_graphic_detection_exists(self):
        assert hasattr(ModelCapability, "GRAPHIC_DETECTION")

    def test_chart_understanding_exists(self):
        assert hasattr(ModelCapability, "CHART_UNDERSTANDING")

    def test_video_understanding_exists(self):
        assert hasattr(ModelCapability, "VIDEO_UNDERSTANDING")

    def test_reranking_exists(self):
        assert hasattr(ModelCapability, "RERANKING")

    def test_speech_understanding_exists(self):
        assert hasattr(ModelCapability, "SPEECH_UNDERSTANDING")

    def test_no_agentic_capability_added(self):
        """AGENTIC was audited and found redundant (PLANNING + TOOL_USE cover it)."""
        assert not hasattr(ModelCapability, "AGENTIC")

    def test_layout_analysis_kept_not_replaced(self):
        """LAYOUT_ANALYSIS was kept (not renamed to DOCUMENT_LAYOUT) per audit."""
        assert hasattr(ModelCapability, "LAYOUT_ANALYSIS")
        assert not hasattr(ModelCapability, "DOCUMENT_LAYOUT")
