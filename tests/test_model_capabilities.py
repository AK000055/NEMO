"""
ORBIT — tests/test_model_capabilities.py
==========================================
Tests for ModelCapability enum taxonomy.

Groups:
    A  Enum completeness — all expected members exist
    B  Enum values are unique
    C  Category membership checks
    D  Importability and __all__ consistency

Run: python -m pytest tests/test_model_capabilities.py -v
"""
import pytest
from core.models.capabilities import ModelCapability


# ═══════════════════════════════════════════════════════════════════════════════
# Group A — Required members exist
# ═══════════════════════════════════════════════════════════════════════════════

class TestRequiredMembers:
    """All expected ModelCapability members must be present."""

    _EXPECTED = [
        # Text / language
        "GENERAL_CHAT", "REASONING", "CODING", "PLANNING",
        "LONG_CONTEXT", "SUMMARIZATION", "TOOL_USE", "STRUCTURED_OUTPUT",
        # Multimodal
        "VISION", "OCR", "DOCUMENT_UNDERSTANDING", "TABLE_EXTRACTION",
        "LAYOUT_ANALYSIS", "EMBEDDINGS",
        # Audio
        "SPEECH_TO_TEXT", "TEXT_TO_SPEECH",
        # Media generation
        "IMAGE_GENERATION", "VIDEO_GENERATION", "LIPSYNC",
        # Special
        "UNKNOWN",
    ]

    @pytest.mark.parametrize("name", _EXPECTED)
    def test_member_exists(self, name):
        assert hasattr(ModelCapability, name), f"Missing ModelCapability.{name}"

    @pytest.mark.parametrize("name", _EXPECTED)
    def test_member_is_capability(self, name):
        member = getattr(ModelCapability, name)
        assert isinstance(member, ModelCapability)


# ═══════════════════════════════════════════════════════════════════════════════
# Group B — Enum invariants
# ═══════════════════════════════════════════════════════════════════════════════

class TestEnumInvariants:
    def test_all_values_unique(self):
        values = [m.value for m in ModelCapability]
        assert len(values) == len(set(values)), "ModelCapability has duplicate values"

    def test_minimum_member_count(self):
        assert len(ModelCapability) >= 20, "Expected at least 20 ModelCapability members"

    def test_members_are_iterable(self):
        members = list(ModelCapability)
        assert len(members) > 0

    def test_unknown_member_exists(self):
        assert ModelCapability.UNKNOWN is not None

    def test_members_have_int_values(self):
        for cap in ModelCapability:
            assert isinstance(cap.value, int), f"{cap.name} value is not int"


# ═══════════════════════════════════════════════════════════════════════════════
# Group C — Membership in frozensets (as used by ModelDescriptor)
# ═══════════════════════════════════════════════════════════════════════════════

class TestFrozensetUsage:
    def test_capability_in_frozenset(self):
        caps = frozenset({ModelCapability.REASONING, ModelCapability.CODING})
        assert ModelCapability.REASONING in caps
        assert ModelCapability.CODING in caps
        assert ModelCapability.VISION not in caps

    def test_frozenset_equality(self):
        a = frozenset({ModelCapability.GENERAL_CHAT, ModelCapability.CODING})
        b = frozenset({ModelCapability.CODING, ModelCapability.GENERAL_CHAT})
        assert a == b

    def test_capability_hashable(self):
        """ModelCapability members must be hashable for use in frozensets."""
        s = {ModelCapability.REASONING}
        assert ModelCapability.REASONING in s

    def test_all_capabilities_hashable(self):
        s = frozenset(ModelCapability)
        assert len(s) == len(ModelCapability)


# ═══════════════════════════════════════════════════════════════════════════════
# Group D — Import integrity
# ═══════════════════════════════════════════════════════════════════════════════

class TestImportIntegrity:
    def test_import_from_package(self):
        from core.models import ModelCapability as MC
        assert MC is ModelCapability

    def test_import_direct(self):
        from core.models.capabilities import ModelCapability as MC
        assert MC is ModelCapability

    def test_repr_contains_name(self):
        r = repr(ModelCapability.REASONING)
        assert "REASONING" in r

    def test_name_attribute(self):
        assert ModelCapability.CODING.name == "CODING"
        assert ModelCapability.VISION.name == "VISION"
