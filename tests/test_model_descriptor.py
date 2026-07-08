"""
ORBIT — tests/test_model_descriptor.py
=========================================
Tests for ModelDescriptor frozen dataclass.

Groups:
    A  Construction — valid descriptors, all fields
    B  Field validation — empty model_id / provider raises
    C  Immutability — frozen dataclass rejects mutation
    D  has_capability() method
    E  to_dict() serialization
    F  Metadata safety — shallow copy prevents mutation
    G  __repr__ format
    H  Default field values

Run: python -m pytest tests/test_model_descriptor.py -v
"""
import pytest
from core.models.capabilities import ModelCapability
from core.models.descriptor   import ModelDescriptor


# ── Test fixtures ─────────────────────────────────────────────────────────────

def _make_descriptor(**overrides) -> ModelDescriptor:
    defaults = dict(
        model_id     = "test/model-v1",
        display_name = "Test Model v1",
        provider     = "test_provider",
        capabilities = frozenset({ModelCapability.GENERAL_CHAT, ModelCapability.REASONING}),
        context_window = 8_000,
        supports_streaming = True,
        supports_tools     = True,
        priority = 1,
        enabled  = True,
        experimental = False,
        metadata = {"family": "test", "source": "unit_test"},
    )
    defaults.update(overrides)
    return ModelDescriptor(**defaults)


# ═══════════════════════════════════════════════════════════════════════════════
# Group A — Construction
# ═══════════════════════════════════════════════════════════════════════════════

class TestConstruction:
    def test_basic_construction(self):
        d = _make_descriptor()
        assert d.model_id      == "test/model-v1"
        assert d.display_name  == "Test Model v1"
        assert d.provider      == "test_provider"
        assert d.priority      == 1
        assert d.enabled       is True
        assert d.experimental  is False

    def test_capabilities_are_frozenset(self):
        d = _make_descriptor()
        assert isinstance(d.capabilities, frozenset)

    def test_modalities_default_text(self):
        d = _make_descriptor()
        assert "text" in d.modalities_in
        assert "text" in d.modalities_out

    def test_custom_modalities(self):
        d = _make_descriptor(
            modalities_in  = frozenset({"text", "image"}),
            modalities_out = frozenset({"text"}),
        )
        assert "image" in d.modalities_in
        assert "text"  in d.modalities_out

    def test_context_window_none(self):
        d = _make_descriptor(context_window=None)
        assert d.context_window is None

    def test_context_window_integer(self):
        d = _make_descriptor(context_window=128_000)
        assert d.context_window == 128_000

    def test_all_bool_fields(self):
        d = _make_descriptor(
            supports_streaming=False,
            supports_tools=False,
            supports_structured_output=True,
        )
        assert d.supports_streaming         is False
        assert d.supports_tools             is False
        assert d.supports_structured_output is True

    def test_disabled_model(self):
        d = _make_descriptor(enabled=False)
        assert d.enabled is False

    def test_experimental_model(self):
        d = _make_descriptor(experimental=True)
        assert d.experimental is True


# ═══════════════════════════════════════════════════════════════════════════════
# Group B — Validation
# ═══════════════════════════════════════════════════════════════════════════════

class TestValidation:
    def test_empty_model_id_raises(self):
        with pytest.raises(ValueError, match="model_id"):
            _make_descriptor(model_id="")

    def test_whitespace_model_id_raises(self):
        with pytest.raises(ValueError, match="model_id"):
            _make_descriptor(model_id="   ")

    def test_empty_provider_raises(self):
        with pytest.raises(ValueError, match="provider"):
            _make_descriptor(provider="")

    def test_whitespace_provider_raises(self):
        with pytest.raises(ValueError, match="provider"):
            _make_descriptor(provider="   ")

    def test_valid_slash_model_id(self):
        # Model IDs like "meta/llama-3.1-70b-instruct" must be accepted
        d = _make_descriptor(model_id="meta/llama-3.1-70b-instruct")
        assert d.model_id == "meta/llama-3.1-70b-instruct"


# ═══════════════════════════════════════════════════════════════════════════════
# Group C — Immutability
# ═══════════════════════════════════════════════════════════════════════════════

class TestImmutability:
    def test_cannot_set_model_id(self):
        d = _make_descriptor()
        with pytest.raises((AttributeError, TypeError)):
            d.model_id = "new/model"  # type: ignore

    def test_cannot_set_enabled(self):
        d = _make_descriptor()
        with pytest.raises((AttributeError, TypeError)):
            d.enabled = False  # type: ignore

    def test_cannot_set_capabilities(self):
        d = _make_descriptor()
        with pytest.raises((AttributeError, TypeError)):
            d.capabilities = frozenset()  # type: ignore

    def test_descriptor_not_hashable_due_to_dict_field(self):
        """Frozen dataclass with a dict field is NOT hashable by Python rules.
        ModelDescriptor correctly prioritises usability over hashability here.
        """
        d = _make_descriptor()
        with pytest.raises(TypeError):
            hash(d)

    def test_two_equal_descriptors_are_equal(self):
        d1 = _make_descriptor()
        d2 = _make_descriptor()
        assert d1 == d2


# ═══════════════════════════════════════════════════════════════════════════════
# Group D — has_capability()
# ═══════════════════════════════════════════════════════════════════════════════

class TestHasCapability:
    def test_has_present_capability(self):
        d = _make_descriptor(
            capabilities=frozenset({ModelCapability.REASONING, ModelCapability.CODING})
        )
        assert d.has_capability(ModelCapability.REASONING)
        assert d.has_capability(ModelCapability.CODING)

    def test_does_not_have_absent_capability(self):
        d = _make_descriptor(
            capabilities=frozenset({ModelCapability.GENERAL_CHAT})
        )
        assert not d.has_capability(ModelCapability.VISION)
        assert not d.has_capability(ModelCapability.CODING)

    def test_empty_capabilities(self):
        d = _make_descriptor(capabilities=frozenset())
        assert not d.has_capability(ModelCapability.REASONING)

    def test_unknown_capability(self):
        d = _make_descriptor(capabilities=frozenset({ModelCapability.UNKNOWN}))
        assert d.has_capability(ModelCapability.UNKNOWN)


# ═══════════════════════════════════════════════════════════════════════════════
# Group E — to_dict() serialization
# ═══════════════════════════════════════════════════════════════════════════════

class TestToDict:
    def test_returns_dict(self):
        d = _make_descriptor()
        result = d.to_dict()
        assert isinstance(result, dict)

    def test_required_keys_present(self):
        d = _make_descriptor()
        result = d.to_dict()
        expected_keys = {
            "model_id", "display_name", "provider", "capabilities",
            "modalities_in", "modalities_out", "context_window",
            "supports_streaming", "supports_tools", "supports_structured_output",
            "priority", "enabled", "experimental", "metadata",
        }
        assert expected_keys <= set(result.keys())

    def test_capabilities_serialized_as_sorted_names(self):
        d = _make_descriptor(
            capabilities=frozenset({ModelCapability.CODING, ModelCapability.REASONING})
        )
        result = d.to_dict()
        caps = result["capabilities"]
        assert isinstance(caps, list)
        assert "CODING" in caps
        assert "REASONING" in caps
        # Must be sorted
        assert caps == sorted(caps)

    def test_modalities_serialized_as_sorted_lists(self):
        d = _make_descriptor(modalities_in=frozenset({"image", "text"}))
        result = d.to_dict()
        assert isinstance(result["modalities_in"], list)
        assert result["modalities_in"] == sorted(result["modalities_in"])

    def test_metadata_is_dict_copy(self):
        original_meta = {"family": "test"}
        d = _make_descriptor(metadata=original_meta)
        result = d.to_dict()
        # Mutating result should not affect descriptor
        result["metadata"]["new_key"] = "evil"
        assert "new_key" not in d.metadata

    def test_context_window_none_preserved(self):
        d = _make_descriptor(context_window=None)
        assert d.to_dict()["context_window"] is None


# ═══════════════════════════════════════════════════════════════════════════════
# Group F — Metadata safety
# ═══════════════════════════════════════════════════════════════════════════════

class TestMetadataSafety:
    def test_metadata_is_copy_not_same_object(self):
        original = {"key": "value"}
        d = _make_descriptor(metadata=original)
        # Mutating original after construction should not affect descriptor
        original["injected"] = "attack"
        assert "injected" not in d.metadata

    def test_metadata_values_accessible(self):
        d = _make_descriptor(metadata={"family": "llama3", "size": "70B"})
        assert d.metadata["family"] == "llama3"
        assert d.metadata["size"] == "70B"

    def test_empty_metadata_ok(self):
        d = _make_descriptor(metadata={})
        assert d.metadata == {}

    def test_no_api_key_in_metadata(self):
        """Metadata must never contain API keys (policy check)."""
        sensitive_keys = {"api_key", "NVIDIA_API_KEY", "GEMINI_API_KEY",
                          "password", "secret", "token"}
        d = _make_descriptor(metadata={"family": "test"})
        for k in d.metadata:
            assert k.lower() not in {s.lower() for s in sensitive_keys}


# ═══════════════════════════════════════════════════════════════════════════════
# Group G — __repr__
# ═══════════════════════════════════════════════════════════════════════════════

class TestRepr:
    def test_repr_contains_model_id(self):
        d = _make_descriptor()
        r = repr(d)
        assert "test/model-v1" in r

    def test_repr_contains_provider(self):
        d = _make_descriptor()
        r = repr(d)
        assert "test_provider" in r

    def test_repr_contains_enabled(self):
        d = _make_descriptor(enabled=True)
        r = repr(d)
        assert "enabled=True" in r

    def test_repr_is_string(self):
        d = _make_descriptor()
        assert isinstance(repr(d), str)


# ═══════════════════════════════════════════════════════════════════════════════
# Group H — Default values
# ═══════════════════════════════════════════════════════════════════════════════

class TestDefaults:
    def test_default_context_window_is_none(self):
        d = ModelDescriptor(
            model_id="test/model",
            display_name="Test",
            provider="test",
        )
        assert d.context_window is None

    def test_default_streaming_false(self):
        d = ModelDescriptor(model_id="test/model", display_name="Test", provider="test")
        assert d.supports_streaming is False

    def test_default_tools_false(self):
        d = ModelDescriptor(model_id="test/model", display_name="Test", provider="test")
        assert d.supports_tools is False

    def test_default_structured_output_false(self):
        d = ModelDescriptor(model_id="test/model", display_name="Test", provider="test")
        assert d.supports_structured_output is False

    def test_default_priority_is_5(self):
        d = ModelDescriptor(model_id="test/model", display_name="Test", provider="test")
        assert d.priority == 5

    def test_default_enabled_true(self):
        d = ModelDescriptor(model_id="test/model", display_name="Test", provider="test")
        assert d.enabled is True

    def test_default_experimental_false(self):
        d = ModelDescriptor(model_id="test/model", display_name="Test", provider="test")
        assert d.experimental is False

    def test_default_capabilities_empty(self):
        d = ModelDescriptor(model_id="test/model", display_name="Test", provider="test")
        assert d.capabilities == frozenset()

    def test_default_modalities_text(self):
        d = ModelDescriptor(model_id="test/model", display_name="Test", provider="test")
        assert "text" in d.modalities_in
        assert "text" in d.modalities_out
