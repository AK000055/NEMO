"""
ORBIT — tests/test_model_registry.py
=======================================
Tests for ModelRegistry thread-safe metadata store.

Groups:
    A  No-crash guarantee — registry never raises on init
    B  register() — success, TypeError, ValueError (duplicate)
    C  unregister() — success, not-found returns False
    D  get() — found, not-found
    E  is_registered() — true, false
    F  enable() / disable() — success, KeyError on missing
    G  list_models() — all, enabled_only, sorted
    H  list_by_provider() — filter, enabled_only
    I  list_by_capability() — filter, enabled_only
    J  clear()
    K  __len__ / __repr__
    L  Thread safety — concurrent registration (smoke)
    M  Idempotent registration (already-registered = ValueError)

Run: python -m pytest tests/test_model_registry.py -v
"""
import threading
import pytest

from core.models.capabilities import ModelCapability
from core.models.descriptor   import ModelDescriptor
from core.models.registry     import ModelRegistry


# ── Helpers ───────────────────────────────────────────────────────────────────

def _desc(model_id="m1", provider="test", priority=1, enabled=True,
          capabilities=None) -> ModelDescriptor:
    return ModelDescriptor(
        model_id     = model_id,
        display_name = f"Test {model_id}",
        provider     = provider,
        capabilities = frozenset(capabilities or []),
        priority     = priority,
        enabled      = enabled,
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Group A — No-crash guarantee
# ═══════════════════════════════════════════════════════════════════════════════

class TestNoCrash:
    def test_init_never_raises(self):
        r = ModelRegistry()
        assert r is not None

    def test_repr_never_raises(self):
        r = ModelRegistry()
        assert isinstance(repr(r), str)

    def test_len_never_raises(self):
        r = ModelRegistry()
        assert len(r) == 0


# ═══════════════════════════════════════════════════════════════════════════════
# Group B — register()
# ═══════════════════════════════════════════════════════════════════════════════

class TestRegister:
    def test_register_valid_descriptor(self):
        r = ModelRegistry()
        r.register(_desc("model1", "gemini"))
        assert len(r) == 1

    def test_register_multiple_providers(self):
        r = ModelRegistry()
        r.register(_desc("model1", "gemini"))
        r.register(_desc("model1", "nvidia"))  # Same model_id, different provider
        assert len(r) == 2

    def test_register_same_key_raises_valueerror(self):
        r = ModelRegistry()
        r.register(_desc("model1", "gemini"))
        with pytest.raises(ValueError, match="already registered"):
            r.register(_desc("model1", "gemini"))

    def test_register_non_descriptor_raises_typeerror(self):
        r = ModelRegistry()
        with pytest.raises(TypeError):
            r.register("not_a_descriptor")  # type: ignore

    def test_register_none_raises(self):
        r = ModelRegistry()
        with pytest.raises((TypeError, AttributeError)):
            r.register(None)  # type: ignore

    def test_register_returns_none(self):
        r = ModelRegistry()
        result = r.register(_desc())
        assert result is None


# ═══════════════════════════════════════════════════════════════════════════════
# Group C — unregister()
# ═══════════════════════════════════════════════════════════════════════════════

class TestUnregister:
    def test_unregister_existing_returns_true(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        assert r.unregister("p1", "m1") is True
        assert len(r) == 0

    def test_unregister_nonexistent_returns_false(self):
        r = ModelRegistry()
        assert r.unregister("ghost", "nomodel") is False

    def test_unregister_then_reregister_ok(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        r.unregister("p1", "m1")
        r.register(_desc("m1", "p1"))  # Should not raise
        assert len(r) == 1


# ═══════════════════════════════════════════════════════════════════════════════
# Group D — get()
# ═══════════════════════════════════════════════════════════════════════════════

class TestGet:
    def test_get_registered_returns_descriptor(self):
        r = ModelRegistry()
        d = _desc("m1", "nvidia")
        r.register(d)
        result = r.get("nvidia", "m1")
        assert result is not None
        assert result.model_id == "m1"
        assert result.provider == "nvidia"

    def test_get_not_registered_returns_none(self):
        r = ModelRegistry()
        assert r.get("nvidia", "ghost_model") is None

    def test_get_wrong_provider_returns_none(self):
        r = ModelRegistry()
        r.register(_desc("m1", "gemini"))
        assert r.get("nvidia", "m1") is None

    def test_get_after_unregister_returns_none(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        r.unregister("p1", "m1")
        assert r.get("p1", "m1") is None


# ═══════════════════════════════════════════════════════════════════════════════
# Group E — is_registered()
# ═══════════════════════════════════════════════════════════════════════════════

class TestIsRegistered:
    def test_registered_returns_true(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        assert r.is_registered("p1", "m1") is True

    def test_not_registered_returns_false(self):
        r = ModelRegistry()
        assert r.is_registered("p1", "m1") is False

    def test_after_unregister_returns_false(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        r.unregister("p1", "m1")
        assert r.is_registered("p1", "m1") is False


# ═══════════════════════════════════════════════════════════════════════════════
# Group F — enable() / disable()
# ═══════════════════════════════════════════════════════════════════════════════

class TestEnableDisable:
    def test_disable_sets_enabled_false(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1", enabled=True))
        r.disable("p1", "m1")
        d = r.get("p1", "m1")
        assert d is not None
        assert d.enabled is False

    def test_enable_sets_enabled_true(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1", enabled=False))
        r.enable("p1", "m1")
        d = r.get("p1", "m1")
        assert d is not None
        assert d.enabled is True

    def test_disable_not_registered_raises_keyerror(self):
        r = ModelRegistry()
        with pytest.raises(KeyError):
            r.disable("ghost", "nomodel")

    def test_enable_not_registered_raises_keyerror(self):
        r = ModelRegistry()
        with pytest.raises(KeyError):
            r.enable("ghost", "nomodel")

    def test_disable_preserves_other_fields(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1", priority=3))
        r.disable("p1", "m1")
        d = r.get("p1", "m1")
        assert d.priority == 3
        assert d.model_id == "m1"


# ═══════════════════════════════════════════════════════════════════════════════
# Group G — list_models()
# ═══════════════════════════════════════════════════════════════════════════════

class TestListModels:
    def test_empty_registry_returns_empty_list(self):
        r = ModelRegistry()
        assert r.list_models() == []

    def test_returns_all_registered(self):
        r = ModelRegistry()
        r.register(_desc("m1", "gemini"))
        r.register(_desc("m2", "nvidia"))
        r.register(_desc("m3", "ollama"))
        assert len(r.list_models()) == 3

    def test_enabled_only_excludes_disabled(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1", enabled=True))
        r.register(_desc("m2", "p1", enabled=False))
        result = r.list_models(enabled_only=True)
        assert len(result) == 1
        assert result[0].model_id == "m1"

    def test_result_is_sorted_by_provider_then_priority(self):
        r = ModelRegistry()
        r.register(_desc("m2", "gemini", priority=2))
        r.register(_desc("m1", "gemini", priority=1))
        r.register(_desc("m1", "nvidia", priority=1))
        result = r.list_models()
        providers = [d.provider for d in result]
        # gemini should come before nvidia (alphabetical)
        assert providers.index("gemini") < providers.index("nvidia")

    def test_result_is_list_not_view(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        result = r.list_models()
        # Mutating result list should not affect registry
        result.clear()
        assert len(r) == 1


# ═══════════════════════════════════════════════════════════════════════════════
# Group H — list_by_provider()
# ═══════════════════════════════════════════════════════════════════════════════

class TestListByProvider:
    def test_returns_only_matching_provider(self):
        r = ModelRegistry()
        r.register(_desc("m1", "nvidia"))
        r.register(_desc("m2", "gemini"))
        result = r.list_by_provider("nvidia")
        assert all(d.provider == "nvidia" for d in result)
        assert len(result) == 1

    def test_unknown_provider_returns_empty(self):
        r = ModelRegistry()
        r.register(_desc("m1", "gemini"))
        assert r.list_by_provider("nonexistent") == []

    def test_enabled_only_works(self):
        r = ModelRegistry()
        r.register(_desc("m1", "nvidia", enabled=True))
        r.register(_desc("m2", "nvidia", enabled=False))
        result = r.list_by_provider("nvidia", enabled_only=True)
        assert len(result) == 1

    def test_sorted_by_priority(self):
        r = ModelRegistry()
        r.register(_desc("m3", "nvidia", priority=3))
        r.register(_desc("m1", "nvidia", priority=1))
        r.register(_desc("m2", "nvidia", priority=2))
        result = r.list_by_provider("nvidia")
        priorities = [d.priority for d in result]
        assert priorities == sorted(priorities)


# ═══════════════════════════════════════════════════════════════════════════════
# Group I — list_by_capability()
# ═══════════════════════════════════════════════════════════════════════════════

class TestListByCapability:
    def test_returns_only_models_with_capability(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1", capabilities=[ModelCapability.CODING]))
        r.register(_desc("m2", "p1", capabilities=[ModelCapability.VISION]))
        result = r.list_by_capability(ModelCapability.CODING)
        assert len(result) == 1
        assert result[0].model_id == "m1"

    def test_no_matching_returns_empty(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1", capabilities=[ModelCapability.CODING]))
        result = r.list_by_capability(ModelCapability.VISION)
        assert result == []

    def test_multiple_matching_providers(self):
        r = ModelRegistry()
        r.register(_desc("m1", "gemini", capabilities=[ModelCapability.REASONING]))
        r.register(_desc("m2", "nvidia", capabilities=[ModelCapability.REASONING]))
        result = r.list_by_capability(ModelCapability.REASONING)
        assert len(result) == 2

    def test_enabled_only_works(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1", enabled=True,  capabilities=[ModelCapability.CODING]))
        r.register(_desc("m2", "p1", enabled=False, capabilities=[ModelCapability.CODING]))
        result = r.list_by_capability(ModelCapability.CODING, enabled_only=True)
        assert len(result) == 1


# ═══════════════════════════════════════════════════════════════════════════════
# Group J — clear()
# ═══════════════════════════════════════════════════════════════════════════════

class TestClear:
    def test_clear_removes_all(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        r.register(_desc("m2", "p2"))
        r.clear()
        assert len(r) == 0
        assert r.list_models() == []

    def test_clear_empty_registry_no_error(self):
        r = ModelRegistry()
        r.clear()  # Should not raise
        assert len(r) == 0

    def test_can_register_after_clear(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        r.clear()
        r.register(_desc("m1", "p1"))  # Should not raise ValueError
        assert len(r) == 1


# ═══════════════════════════════════════════════════════════════════════════════
# Group K — __len__ / __repr__
# ═══════════════════════════════════════════════════════════════════════════════

class TestLenRepr:
    def test_len_empty(self):
        assert len(ModelRegistry()) == 0

    def test_len_increments_on_register(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        assert len(r) == 1
        r.register(_desc("m2", "p1"))
        assert len(r) == 2

    def test_len_decrements_on_unregister(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        r.unregister("p1", "m1")
        assert len(r) == 0

    def test_repr_contains_models_count(self):
        r = ModelRegistry()
        r.register(_desc("m1", "p1"))
        r.register(_desc("m2", "p1"))
        assert "2" in repr(r)

    def test_repr_is_string(self):
        assert isinstance(repr(ModelRegistry()), str)


# ═══════════════════════════════════════════════════════════════════════════════
# Group L — Thread safety smoke test
# ═══════════════════════════════════════════════════════════════════════════════

class TestThreadSafety:
    def test_concurrent_registration_no_crash(self):
        """Concurrent registrations to different keys should not crash."""
        r = ModelRegistry()
        errors = []

        def register_batch(thread_id: int):
            try:
                for i in range(10):
                    d = _desc(f"model-{thread_id}-{i}", f"provider-{thread_id}")
                    r.register(d)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=register_batch, args=(i,)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"Thread errors: {errors}"
        assert len(r) == 50  # 5 threads × 10 models each

    def test_concurrent_reads_no_crash(self):
        """Concurrent reads while mutating should not crash."""
        r = ModelRegistry()
        for i in range(20):
            r.register(_desc(f"m{i}", "p1"))

        errors = []
        def read_loop():
            try:
                for _ in range(100):
                    _ = r.list_models()
                    _ = r.list_by_provider("p1")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=read_loop) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors


# ═══════════════════════════════════════════════════════════════════════════════
# Group M — Builtin models registration
# ═══════════════════════════════════════════════════════════════════════════════

class TestBuiltinModels:
    def test_register_builtin_returns_count(self):
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        count = register_builtin_models(r)
        assert count >= 8  # 5 NVIDIA + 2 Gemini + 1 Ollama

    def test_builtin_idempotent(self):
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        n1 = register_builtin_models(r)
        n2 = register_builtin_models(r)  # Second call should skip all
        assert n2 == 0
        assert len(r) == n1

    def test_nvidia_models_registered(self):
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        register_builtin_models(r)
        nvidia_models = r.list_by_provider("nvidia")
        assert len(nvidia_models) == 5

    def test_gemini_models_registered(self):
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        register_builtin_models(r)
        gemini_models = r.list_by_provider("gemini")
        assert len(gemini_models) >= 1

    def test_specific_nvidia_model_registered(self):
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        register_builtin_models(r)
        d = r.get("nvidia", "meta/llama-3.1-70b-instruct")
        assert d is not None
        assert d.provider == "nvidia"

    def test_deepseek_r1_registered(self):
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        register_builtin_models(r)
        d = r.get("nvidia", "deepseek-ai/deepseek-r1")
        assert d is not None
        assert d.has_capability(ModelCapability.REASONING)

    def test_qwen_coder_registered(self):
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        register_builtin_models(r)
        d = r.get("nvidia", "qwen/qwen2.5-coder-32b-instruct")
        assert d is not None
        assert d.has_capability(ModelCapability.CODING)

    def test_nvidia_only_registration(self):
        from core.models.builtin_models import register_builtin_models
        r = ModelRegistry()
        n = register_builtin_models(r, nvidia=True, gemini=False, ollama=False)
        assert n == 5
        assert r.list_by_provider("gemini") == []
        assert r.list_by_provider("ollama") == []
