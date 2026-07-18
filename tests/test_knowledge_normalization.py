"""
tests/test_knowledge_normalization.py
======================================
Tests for EvidenceNormalizer — validation, clamping, secret stripping, state transition.
"""
import time
import pytest
from core.knowledge.defaults import KnowledgeSource
from core.knowledge.normalize import EvidenceNormalizer
from core.knowledge.package  import EvidenceItem, KnowledgeState

_N = EvidenceNormalizer()


def _raw(content="Valid content.", confidence=0.8, authority=0.7, recency=0.6,
         meta=None, id_="ev001", title="Title"):
    return EvidenceItem(
        id              = id_,
        source          = KnowledgeSource.MEMORY,
        title           = title,
        content         = content,
        citation        = "",
        timestamp       = time.time(),
        confidence      = confidence,
        authority_score = authority,
        recency_score   = recency,
        state           = KnowledgeState.RAW,
        metadata        = meta or {},
    )


class TestNormalizerValid:
    def test_state_becomes_normalized(self):
        result = _N.normalize([_raw()])
        assert len(result) == 1
        assert result[0].state == KnowledgeState.NORMALIZED

    def test_normalization_version_stamped(self):
        result = _N.normalize([_raw()])
        assert result[0].metadata.get("normalization_version") == "1.0"

    def test_whitespace_stripped(self):
        result = _N.normalize([_raw(content="  content  ", title="  title  ")])
        assert result[0].content == "content"
        assert result[0].title == "title"

    def test_multiple_items(self):
        items = [_raw(id_=f"ev{i:03d}") for i in range(5)]
        result = _N.normalize(items)
        assert len(result) == 5
        assert all(i.state == KnowledgeState.NORMALIZED for i in result)


class TestNormalizerClamping:
    def test_confidence_over_1_clamped(self):
        result = _N.normalize([_raw(confidence=5.0)])
        assert result[0].confidence == 1.0

    def test_confidence_under_0_clamped(self):
        result = _N.normalize([_raw(confidence=-1.0)])
        assert result[0].confidence == 0.0

    def test_authority_clamped(self):
        result = _N.normalize([_raw(authority=99.9)])
        assert result[0].authority_score == 1.0

    def test_recency_clamped(self):
        result = _N.normalize([_raw(recency=-0.5)])
        assert result[0].recency_score == 0.0


class TestNormalizerMalformed:
    def test_empty_content_discarded(self):
        result = _N.normalize([_raw(content="")])
        assert len(result) == 0

    def test_empty_id_discarded(self):
        result = _N.normalize([_raw(id_="")])
        assert len(result) == 0

    def test_mixed_valid_invalid(self):
        items = [_raw(id_="ev001"), _raw(content="", id_="ev002"), _raw(id_="ev003")]
        result = _N.normalize(items)
        assert len(result) == 2


class TestNormalizerSecretStripping:
    def test_password_stripped(self):
        result = _N.normalize([_raw(meta={"password": "secret123", "key": "good_key"})])
        meta = result[0].metadata
        assert "password" not in meta

    def test_api_key_stripped(self):
        result = _N.normalize([_raw(meta={"api_key": "abc123", "category": "test"})])
        meta = result[0].metadata
        assert "api_key" not in meta

    def test_safe_keys_preserved(self):
        result = _N.normalize([_raw(meta={"category": "pref", "type": "app"})])
        meta = result[0].metadata
        assert meta.get("category") == "pref"
