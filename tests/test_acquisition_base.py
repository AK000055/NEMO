"""
tests/test_acquisition_base.py
================================
Tests for BaseAdapter abstract contract.
"""
import pytest
from unittest.mock import MagicMock
from core.knowledge.acquisition.base import BaseAdapter
from core.knowledge.package import EvidenceItem
from core.knowledge.request import KnowledgeRequest


class ConcreteAdapter(BaseAdapter):
    """Minimal concrete implementation for testing."""
    source_name       = "memory"
    priority          = 10
    supports_parallel = True

    def acquire(self, goal, runtime, request=None):
        return []


class AlwaysHealthyAdapter(BaseAdapter):
    source_name = "context"
    def acquire(self, goal, runtime, request=None):
        return []
    def health_check(self) -> bool:
        return True


class AlwaysUnhealthyAdapter(BaseAdapter):
    source_name = "web"
    def acquire(self, goal, runtime, request=None):
        return []
    def health_check(self) -> bool:
        return False


class TestBaseAdapterContract:
    def test_cannot_instantiate_base_directly(self):
        with pytest.raises(TypeError):
            BaseAdapter()

    def test_concrete_instantiation(self):
        a = ConcreteAdapter()
        assert a is not None

    def test_enabled_default_true(self):
        a = ConcreteAdapter()
        assert a.enabled is True

    def test_disabled_via_config(self):
        a = ConcreteAdapter(config={"enabled": False})
        assert a.enabled is False

    def test_acquire_returns_list(self):
        a = ConcreteAdapter()
        result = a.acquire("test", None)
        assert isinstance(result, list)

    def test_acquire_accepts_request_param(self):
        a = ConcreteAdapter()
        result = a.acquire("test", None, request=None)
        assert result == []

    def test_health_check_default_true_when_enabled(self):
        a = ConcreteAdapter()
        assert a.health_check() is True

    def test_health_check_false_when_disabled(self):
        a = ConcreteAdapter(config={"enabled": False})
        assert a.health_check() is False

    def test_custom_health_check(self):
        assert AlwaysHealthyAdapter().health_check() is True
        assert AlwaysUnhealthyAdapter().health_check() is False


class TestBaseAdapterMetadata:
    def test_metadata_returns_dict(self):
        a = ConcreteAdapter()
        m = a.metadata()
        assert isinstance(m, dict)

    def test_metadata_has_required_keys(self):
        a = ConcreteAdapter()
        m = a.metadata()
        for key in ("source_name", "priority", "enabled",
                    "supports_parallel", "supports_recency",
                    "supports_citations", "version", "health"):
            assert key in m, f"Missing metadata key: {key}"

    def test_metadata_source_name(self):
        a = ConcreteAdapter()
        assert a.metadata()["source_name"] == "memory"

    def test_metadata_json_serializable(self):
        import json
        a = ConcreteAdapter()
        json.dumps(a.metadata())

    def test_metadata_no_secrets(self):
        a = ConcreteAdapter()
        text = str(a.metadata())
        for word in ("password", "api_key", "secret", "token"):
            assert word not in text.lower()


class TestBaseAdapterClassAttributes:
    def test_source_name_string(self):
        assert isinstance(ConcreteAdapter.source_name, str)
        assert ConcreteAdapter.source_name != ""

    def test_priority_int(self):
        assert isinstance(ConcreteAdapter.priority, int)
        assert 1 <= ConcreteAdapter.priority <= 100

    def test_supports_parallel_bool(self):
        assert isinstance(ConcreteAdapter.supports_parallel, bool)

    def test_version_string(self):
        a = ConcreteAdapter()
        assert isinstance(a.version, str)
        assert a.version != ""
