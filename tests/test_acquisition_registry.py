"""
tests/test_acquisition_registry.py
=====================================
Tests for AdapterRegistry: registration, lookup, thread-safety, serialisation.
"""
import pytest
import threading
from core.knowledge.acquisition.registry import AdapterRegistry
from core.knowledge.acquisition.base    import BaseAdapter
from core.knowledge.defaults            import KnowledgeSource


def _make_adapter(name: str, priority: int = 10, enabled: bool = True):
    class _A(BaseAdapter):
        source_name       = name
        version           = "1.0"

        def acquire(self, goal, runtime, request=None):
            return []

    a = _A(config={"enabled": enabled})
    a.__class__.priority = priority
    return a


class TestAdapterRegistryBasic:
    def test_empty_registry_len_zero(self):
        r = AdapterRegistry()
        assert len(r) == 0

    def test_register_increases_len(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        assert len(r) == 1

    def test_get_returns_adapter(self):
        r = AdapterRegistry()
        a = _make_adapter("memory")
        r.register(a)
        assert r.get("memory") is a

    def test_get_unknown_returns_none(self):
        r = AdapterRegistry()
        assert r.get("nonexistent") is None

    def test_contains_check(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        assert "memory" in r
        assert "context" not in r

    def test_source_names(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        r.register(_make_adapter("context"))
        names = r.source_names()
        assert "memory" in names
        assert "context" in names

    def test_unregister_returns_true(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        assert r.unregister("memory") is True
        assert len(r) == 0

    def test_unregister_missing_returns_false(self):
        r = AdapterRegistry()
        assert r.unregister("memory") is False

    def test_register_invalid_type_raises(self):
        r = AdapterRegistry()
        with pytest.raises(TypeError):
            r.register("not an adapter")

    def test_empty_source_name_raises(self):
        r = AdapterRegistry()

        class _Bad(BaseAdapter):
            source_name = ""
            def acquire(self, goal, runtime, request=None): return []

        with pytest.raises(ValueError):
            r.register(_Bad())

    def test_duplicate_registration_replaces(self):
        r = AdapterRegistry()
        a1 = _make_adapter("memory", priority=5)
        a2 = _make_adapter("memory", priority=10)
        r.register(a1)
        r.register(a2)
        assert r.get("memory") is a2


class TestAdapterRegistryListing:
    def test_list_all_sorted_by_priority(self):
        r = AdapterRegistry()
        r.register(_make_adapter("web",     priority=50))
        r.register(_make_adapter("context", priority=20))
        r.register(_make_adapter("memory",  priority=10))
        names = [a.source_name for a in r.list_all()]
        assert names == ["memory", "context", "web"]

    def test_list_enabled_excludes_disabled(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory",  enabled=True))
        r.register(_make_adapter("context", enabled=False))
        enabled = r.list_enabled()
        assert len(enabled) == 1
        assert enabled[0].source_name == "memory"

    def test_list_for_sources_filters_correctly(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        r.register(_make_adapter("context"))
        r.register(_make_adapter("web"))
        result = r.list_for_sources(
            (KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)
        )
        names = [a.source_name for a in result]
        assert "memory" in names
        assert "context" in names
        assert "web" not in names

    def test_get_by_source(self):
        r = AdapterRegistry()
        a = _make_adapter(KnowledgeSource.MEMORY.value)
        r.register(a)
        assert r.get_by_source(KnowledgeSource.MEMORY) is a


class TestAdapterRegistryThreadSafety:
    def test_concurrent_registrations(self):
        r = AdapterRegistry()
        errors = []

        def _register(idx):
            try:
                r.register(_make_adapter(f"source_{idx}"))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=_register, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert len(r) == 20

    def test_concurrent_reads(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        results = []

        def _read():
            results.append(r.get("memory"))

        threads = [threading.Thread(target=_read) for _ in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert all(x is not None for x in results)


class TestAdapterRegistrySerialization:
    def test_to_dict_structure(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        d = r.to_dict()
        assert "registered" in d
        assert "enabled" in d
        assert "adapters" in d

    def test_to_dict_json_serializable(self):
        import json
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        json.dumps(r.to_dict())

    def test_capabilities_returns_dict(self):
        r = AdapterRegistry()
        r.register(_make_adapter("memory"))
        cap = r.capabilities("memory")
        assert isinstance(cap, dict)

    def test_capabilities_missing_returns_none(self):
        r = AdapterRegistry()
        assert r.capabilities("nonexistent") is None
