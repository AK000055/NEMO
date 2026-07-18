"""
tests/test_acquisition_selector.py
=====================================
Tests for SourceSelector: determinism, priority sorting, required/optional split.
"""
import pytest
from core.knowledge.acquisition.registry import AdapterRegistry
from core.knowledge.acquisition.selector import SourceSelector, AdapterPlan
from core.knowledge.acquisition.base    import BaseAdapter
from core.knowledge.defaults            import KnowledgeSource
from core.knowledge.request             import KnowledgeRequest


def _make_adapter(name: str, priority: int = 10, enabled: bool = True,
                  parallel: bool = True):
    class _A(BaseAdapter):
        source_name       = name
        supports_parallel = parallel

        def acquire(self, goal, runtime, request=None):
            return []

    a = _A(config={"enabled": enabled})
    a.__class__.priority = priority
    return a


def _make_request(
    required=None,
    optional=None,
    max_sources: int = 5,
) -> KnowledgeRequest:
    return KnowledgeRequest(
        request_id                  = KnowledgeRequest.make_id(),
        goal                        = "test goal",
        sub_questions               = ("What is the answer?",),
        required_sources            = required or (KnowledgeSource.MEMORY,),
        optional_sources            = optional or (),
        max_sources                 = max_sources,
        requires_recency            = True,
        requires_multiple_sources   = False,
        requires_citations          = False,
        requires_conflict_detection = False,
        requires_validation         = False,
    )


def _build_registry(*adapters) -> AdapterRegistry:
    r = AdapterRegistry()
    for a in adapters:
        r.register(a)
    return r


class TestSourceSelectorDeterminism:
    def test_same_input_same_output(self):
        r = _build_registry(
            _make_adapter("memory",  priority=10),
            _make_adapter("context", priority=20),
        )
        sel = SourceSelector(r)
        req = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)
        )
        plan1 = sel.select(req)
        plan2 = sel.select(req)
        assert plan1.adapter_names() == plan2.adapter_names()

    def test_different_requests_different_plans(self):
        r = _build_registry(
            _make_adapter("memory",  priority=10),
            _make_adapter("context", priority=20),
        )
        sel  = SourceSelector(r)
        req1 = _make_request(required=(KnowledgeSource.MEMORY,))
        req2 = _make_request(required=(KnowledgeSource.CONTEXT,))
        plan1 = sel.select(req1)
        plan2 = sel.select(req2)
        assert plan1.adapter_names() != plan2.adapter_names()


class TestSourceSelectorPrioritySort:
    def test_adapters_sorted_by_priority(self):
        r = _build_registry(
            _make_adapter("web",     priority=50),
            _make_adapter("context", priority=20),
            _make_adapter("memory",  priority=10),
        )
        sel = SourceSelector(r)
        req = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT, KnowledgeSource.WEB)
        )
        plan = sel.select(req)
        names = plan.adapter_names()
        assert names == ["memory", "context", "web"]


class TestSourceSelectorMaxSources:
    def test_max_sources_respected(self):
        r = _build_registry(
            _make_adapter("memory",  priority=10),
            _make_adapter("context", priority=20),
            _make_adapter("web",     priority=50),
        )
        sel = SourceSelector(r)
        req = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT, KnowledgeSource.WEB),
            max_sources=2,
        )
        plan = sel.select(req)
        assert len(plan.adapters) <= 2

    def test_skipped_sources_recorded(self):
        r = _build_registry(
            _make_adapter("memory",  priority=10),
            _make_adapter("context", priority=20),
            _make_adapter("web",     priority=50),
        )
        sel = SourceSelector(r)
        req = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT, KnowledgeSource.WEB),
            max_sources=2,
        )
        plan = sel.select(req)
        assert len(plan.skipped) >= 1


class TestSourceSelectorDisabledAdapters:
    def test_disabled_adapter_excluded(self):
        r = _build_registry(
            _make_adapter("memory",  enabled=True),
            _make_adapter("context", enabled=False),
        )
        sel  = SourceSelector(r)
        req  = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)
        )
        plan = sel.select(req)
        assert "context" not in plan.adapter_names()

    def test_disabled_adapter_in_skipped(self):
        r = _build_registry(
            _make_adapter("memory",  enabled=True),
            _make_adapter("context", enabled=False),
        )
        sel  = SourceSelector(r)
        req  = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)
        )
        plan = sel.select(req)
        assert "context" in plan.skipped


class TestSourceSelectorOptionalSources:
    def test_optional_included_in_capacity(self):
        r = _build_registry(
            _make_adapter("memory",  priority=10),
            _make_adapter("context", priority=20),
        )
        sel = SourceSelector(r)
        req = _make_request(
            required=(KnowledgeSource.MEMORY,),
            optional=(KnowledgeSource.CONTEXT,),
            max_sources=5,
        )
        plan = sel.select(req)
        assert "context" in plan.adapter_names()
        assert "context" in plan.optional

    def test_optional_not_duplicated_if_already_required(self):
        r = _build_registry(
            _make_adapter("memory",  priority=10),
            _make_adapter("context", priority=20),
        )
        sel = SourceSelector(r)
        req = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT),
            optional=(KnowledgeSource.CONTEXT,),
        )
        plan = sel.select(req)
        assert plan.adapter_names().count("context") == 1


class TestSourceSelectorParallelFlag:
    def test_parallel_flag_true_when_all_parallel(self):
        r = _build_registry(
            _make_adapter("memory",  parallel=True),
            _make_adapter("context", parallel=True),
        )
        sel = SourceSelector(r)
        req = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT)
        )
        plan = sel.select(req)
        assert plan.can_parallelise is True

    def test_parallel_flag_false_when_one_not_parallel(self):
        r = _build_registry(
            _make_adapter("memory",  parallel=True),
            _make_adapter("web",     parallel=False),
        )
        sel = SourceSelector(r)
        req = _make_request(
            required=(KnowledgeSource.MEMORY, KnowledgeSource.WEB)
        )
        plan = sel.select(req)
        assert plan.can_parallelise is False


class TestAdapterPlan:
    def test_adapter_plan_is_frozen(self):
        r = _build_registry(_make_adapter("memory"))
        sel  = SourceSelector(r)
        req  = _make_request(required=(KnowledgeSource.MEMORY,))
        plan = sel.select(req)
        with pytest.raises((AttributeError, TypeError)):
            plan.adapters = ()  # type: ignore

    def test_adapter_plan_to_dict_json_serializable(self):
        import json
        r = _build_registry(_make_adapter("memory"))
        sel  = SourceSelector(r)
        req  = _make_request(required=(KnowledgeSource.MEMORY,))
        plan = sel.select(req)
        json.dumps(plan.to_dict())

    def test_overrides_bypass_required_optional(self):
        r = _build_registry(
            _make_adapter("memory",  priority=10),
            _make_adapter("context", priority=20),
        )
        sel  = SourceSelector(r)
        req  = _make_request(required=(KnowledgeSource.MEMORY,))
        plan = sel.select(req, overrides=("context",))
        assert plan.adapter_names() == ["context"]
