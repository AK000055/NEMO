"""
tests/test_knowledge_request.py
=================================
Tests for KnowledgeRequest — immutability, serialization, no secrets.
"""
import pytest
from core.knowledge.request  import KnowledgeRequest
from core.knowledge.defaults import KnowledgeSource

_SOURCES = (KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)

def _make_request(**kwargs):
    defaults = dict(
        request_id                  = "abc123def456",
        goal                        = "Compare NVIDIA and Gemini APIs",
        sub_questions               = ("What are NVIDIA strengths?", "What are Gemini strengths?"),
        required_sources            = _SOURCES,
        optional_sources            = (),
        max_sources                 = 5,
        requires_recency            = True,
        requires_multiple_sources   = True,
        requires_citations          = False,
        requires_conflict_detection = True,
        requires_validation         = True,
        metadata                    = {},
    )
    defaults.update(kwargs)
    return KnowledgeRequest(**defaults)


class TestKnowledgeRequestFrozen:
    def test_is_frozen(self):
        r = _make_request()
        with pytest.raises((AttributeError, TypeError)):
            r.goal = "changed"

    def test_sub_questions_coerced_to_tuple(self):
        r = _make_request(sub_questions=["q1", "q2"])
        assert isinstance(r.sub_questions, tuple)

    def test_required_sources_coerced_to_tuple(self):
        r = _make_request(required_sources=list(_SOURCES))
        assert isinstance(r.required_sources, tuple)

    def test_metadata_coerced_to_dict(self):
        r = _make_request(metadata={"key": "value"})
        assert isinstance(r.metadata, dict)


class TestKnowledgeRequestSerialization:
    def test_to_dict_keys(self):
        r = _make_request()
        d = r.to_dict()
        for key in (
            "request_id", "goal", "sub_questions",
            "required_sources", "optional_sources", "max_sources",
            "requires_recency", "requires_multiple_sources", "requires_citations",
            "requires_conflict_detection", "requires_validation",
        ):
            assert key in d, f"Missing key: {key}"

    def test_to_dict_sources_are_strings(self):
        r = _make_request()
        d = r.to_dict()
        for src in d["required_sources"]:
            assert isinstance(src, str)

    def test_no_secrets_in_to_dict(self):
        r = _make_request(metadata={"password": "hidden"})
        d = r.to_dict()
        text = str(d)
        for bad in ("password", "api_key", "secret", "token"):
            assert bad not in text.lower(), f"Secret leaked: {bad}"

    def test_make_id_is_12_chars(self):
        rid = KnowledgeRequest.make_id()
        assert len(rid) == 12


class TestKnowledgeRequestRepr:
    def test_repr_contains_id_and_goal(self):
        r = _make_request()
        s = repr(r)
        assert r.request_id in s
        assert "Compare" in s
