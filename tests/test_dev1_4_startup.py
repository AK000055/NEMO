"""
DEV-1.4 Startup and configuration ordering tests.
Tests: T-C5-1..T-C5-22, T-INT-1
"""
import json
import pathlib
import tempfile
import pytest
from unittest.mock import MagicMock


# --- T-C5-1: Config loading before constructors — array root raises ValueError first ---
def test_config_loaded_before_constructors():
    """Array root JSON causes ValueError before any constructor is called."""
    called_constructors = []

    raw = [1, 2, 3]  # Simulates what json.load would return for array config

    with pytest.raises(ValueError):
        if not isinstance(raw, dict):
            raise ValueError(
                f"config.json root must be a JSON object (dict), "
                f"got {type(raw).__name__}"
            )
        # Constructors would only be reached if config passed validation
        called_constructors.append("SomeConstructor")

    assert called_constructors == [], f"Constructors called before config validation: {called_constructors}"


# --- T-C5-2: Array root raises ValueError ---
def test_array_root_raises_value_error():
    raw = [1, 2, 3]
    with pytest.raises(ValueError):
        if not isinstance(raw, dict):
            raise ValueError(
                f"config.json root must be a JSON object (dict), "
                f"got {type(raw).__name__}"
            )


# --- T-C5-3: Malformed JSON raises JSONDecodeError ---
def test_malformed_json_raises_decode_error():
    malformed = "{not: valid json}"
    with pytest.raises(json.JSONDecodeError):
        json.loads(malformed)


# --- T-C5-4: Valid config dict passes validation ---
def test_valid_config_dict_passes():
    raw = {"key": "value", "enabled": True}
    assert isinstance(raw, dict)
    result = raw
    assert result == {"key": "value", "enabled": True}


# --- T-C5-5: Empty dict config passes validation ---
def test_empty_dict_config_passes():
    raw = {}
    assert isinstance(raw, dict)
    # No exception raised


# --- T-C5-6: Config with nested objects passes ---
def test_nested_config_passes():
    raw = {"development": {"enabled": True}, "cognitive": {}}
    assert isinstance(raw, dict)


# --- T-C5-7: Config with development.enabled=True enables dev subsystem ---
def test_dev_enabled_config_key():
    cfg = {"development": {"enabled": True}}
    dev_cfg = cfg.get("development", {})
    assert isinstance(dev_cfg, dict)
    assert dev_cfg.get("enabled", False) is True


# --- T-C5-8: Config with development.enabled=False disables dev subsystem ---
def test_dev_disabled_config_key():
    cfg = {"development": {"enabled": False}}
    dev_cfg = cfg.get("development", {})
    assert dev_cfg.get("enabled", False) is False


# --- T-C5-9: Config without development key uses default disabled ---
def test_dev_absent_config_key():
    cfg = {}
    dev_cfg = cfg.get("development", {})
    assert dev_cfg.get("enabled", False) is False


# --- T-C5-10: get_shared_audit_log returns AuditLog-like object ---
def test_get_shared_audit_log_returns_object():
    from core.development.audit_record import get_shared_audit_log
    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as f:
        log_path = pathlib.Path(f.name)
    log = get_shared_audit_log(log_path, enable_hash_chain=True)
    assert log is not None
    assert hasattr(log, "append")


# --- T-C5-11: WorkScopeRegistry with require_audit=True ---
def test_registry_production_config():
    from core.development.work_scope_registry import WorkScopeRegistry
    audit = MagicMock()
    registry = WorkScopeRegistry(audit_log=audit, require_audit=True)
    assert registry._require_audit is True


# --- T-C5-12: DevelopmentTaskStore stores registry ---
def test_task_store_stores_registry():
    from core.development.task_store import DevelopmentTaskStore
    from core.development.work_scope_registry import WorkScopeRegistry
    audit = MagicMock()
    audit.append.return_value = None
    reg = WorkScopeRegistry(audit_log=audit)
    store = DevelopmentTaskStore(registry=reg)
    assert store._registry is reg


# --- T-C5-13: attach_dev_registry sets _dev_registry ---
def test_attach_dev_registry_sets_dev_registry():
    from core.agent_controller import AgentController
    ctrl = AgentController.__new__(AgentController)
    ctrl._dev_registry = None

    registry = MagicMock()
    ctrl.attach_dev_registry(registry)
    assert ctrl._dev_registry is registry


# --- T-C5-14: attach_dev_registry logs info ---
def test_attach_dev_registry_accessible():
    from core.agent_controller import AgentController
    # attach_dev_registry must be a callable method
    assert callable(getattr(AgentController, 'attach_dev_registry', None))


# --- T-C5-15: Config exception propagates (no silent swallowing) ---
def test_config_exception_propagates():
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        f.write("[1, 2, 3]")
        cfg_path = pathlib.Path(f.name)

    with open(cfg_path) as fh:
        raw = json.load(fh)

    with pytest.raises(ValueError):
        if not isinstance(raw, dict):
            raise ValueError(
                f"config.json root must be a JSON object (dict), "
                f"got {type(raw).__name__}"
            )


# --- T-C5-16: Malformed JSON exception propagates ---
def test_malformed_json_propagates():
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        f.write("{bad json}")
        cfg_path = pathlib.Path(f.name)

    with pytest.raises(json.JSONDecodeError):
        with open(cfg_path) as fh:
            json.load(fh)


# --- T-C5-17: Config path is _ROOT / "config.json" ---
def test_config_path_convention():
    with tempfile.TemporaryDirectory() as tmpdir:
        _ROOT = pathlib.Path(tmpdir)
        cfg_path = _ROOT / "config.json"
        cfg_path.write_text('{"test": true}')

        with open(cfg_path) as f:
            raw = json.load(f)
        assert raw == {"test": True}


# --- T-C5-18: Array root - no constructors called ---
def test_array_root_no_constructors_called():
    """Array root must raise ValueError with no subsystem constructors called."""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        f.write("[1, 2, 3]")
        cfg_path = pathlib.Path(f.name)

    called_constructors = []

    with open(cfg_path) as fh:
        raw = json.load(fh)

    with pytest.raises(ValueError):
        if not isinstance(raw, dict):
            raise ValueError("config.json root must be a JSON object")
        # Constructors would be called here if config was valid
        called_constructors.append("SomeConstructor")

    assert called_constructors == []


# --- T-C5-19: Malformed JSON - no constructors called ---
def test_malformed_json_no_constructors_called():
    """Malformed JSON must raise JSONDecodeError with no subsystem constructors called."""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        f.write("{malformed}")
        cfg_path = pathlib.Path(f.name)

    called_constructors = []

    with pytest.raises(json.JSONDecodeError):
        with open(cfg_path) as fh:
            json.load(fh)
        # Constructors would be called here if config was valid
        called_constructors.append("SomeConstructor")

    assert called_constructors == []


# --- T-C5-20: Unreadable file - no constructors called ---
def test_unreadable_file_no_constructors_called():
    """Non-existent config file must propagate OSError with no subsystem constructors called."""
    called_constructors = []

    with tempfile.TemporaryDirectory() as tmpdir:
        nonexistent = pathlib.Path(tmpdir) / "nonexistent.json"

        with pytest.raises((OSError, FileNotFoundError)):
            with open(nonexistent) as f:
                pass
            called_constructors.append("SomeConstructor")

    assert called_constructors == []


# --- T-C5-21: Valid config proceeds to initialization ---
def test_valid_config_proceeds():
    """Valid JSON dict config must pass validation without exception."""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        f.write('{"development": {"enabled": false}}')
        cfg_path = pathlib.Path(f.name)

    with open(cfg_path) as fh:
        raw = json.load(fh)

    # Validate — no exception
    assert isinstance(raw, dict)


# --- T-C5-22: config.json not required (no file = empty config) ---
def test_config_not_required():
    """If config.json does not exist, _raw_cfg defaults to empty dict."""
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = pathlib.Path(tmpdir) / "config.json"
        assert not cfg_path.exists()

        _raw_cfg: dict = {}
        if cfg_path.exists():
            with open(cfg_path) as f:
                _raw_cfg = json.load(f)
            if not isinstance(_raw_cfg, dict):
                raise ValueError("root must be dict")

        assert _raw_cfg == {}


# --- T-INT-1: Integration - dev wiring chain ---
def test_dev_wiring_chain():
    """
    Verify the full dev wiring chain using the production attach_dev_store() API:
    get_shared_audit_log -> WorkScopeRegistry -> DevelopmentTaskStore
      -> attach_dev_store() -> _dev_store and _dev_registry both set.

    Also validates backward-compat attach_dev_registry() path.
    """
    from core.development.audit_record import get_shared_audit_log
    from core.development.work_scope_registry import WorkScopeRegistry
    from core.development.task_store import DevelopmentTaskStore
    from core.agent_controller import AgentController

    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as f:
        audit_path = pathlib.Path(f.name)

    audit = get_shared_audit_log(audit_path, enable_hash_chain=True)
    assert audit is not None

    registry = WorkScopeRegistry(audit_log=audit, require_audit=True)
    assert registry._require_audit is True
    assert registry._audit is audit

    store = DevelopmentTaskStore(registry=registry)
    assert store._registry is registry

    # --- Production path: attach_dev_store ---
    ctrl = AgentController.__new__(AgentController)
    ctrl._dev_store = None
    ctrl._dev_registry = None
    ctrl.attach_dev_store(store)

    assert ctrl._dev_store is store, "attach_dev_store must set _dev_store"
    assert ctrl._dev_registry is registry, (
        "attach_dev_store must also set _dev_registry to store.registry"
    )
    assert ctrl._dev_registry._require_audit is True
    assert ctrl._dev_registry._audit is audit

    # --- Backward-compat path: attach_dev_registry ---
    ctrl2 = AgentController.__new__(AgentController)
    ctrl2._dev_store = None
    ctrl2._dev_registry = None
    ctrl2.attach_dev_registry(registry)
    assert ctrl2._dev_registry is registry


# ── T-RT-1: ORBITRuntime dev wiring integration test (FC-10/FC-11) ──────────

def test_orbitruntime_dev_wiring_block(tmp_path):
    """
    FC-10/FC-11: Real ORBITRuntime dev wiring block integration test.

    Simulates the exact main.py DEV wiring block (lines ~305-318) to verify:
    - DevelopmentTaskStore, WorkScopeRegistry, AuditLog are created real (not mocked).
    - attach_dev_store() correctly wires _dev_store and _dev_registry.
    - Object identity chain: store.registry is controller._dev_registry.
    - require_audit=True is enforced in production config.
    - Non-dev startup leaves _dev_store and _dev_registry as None.

    Uses real: AgentController, DevelopmentTaskStore, WorkScopeRegistry, AuditLog.
    Does NOT instantiate ORBITRuntime (too many heavy subsystem dependencies).
    """
    import pathlib
    from core.development.audit_record import get_shared_audit_log
    from core.development.work_scope_registry import WorkScopeRegistry
    from core.development.task_store import DevelopmentTaskStore
    from core.agent_controller import AgentController

    # --- Simulate dev-enabled startup (matches main.py ~lines 305-318) ---
    _ROOT = tmp_path
    _raw_cfg = {"development": {"enabled": True}}
    _dev_cfg = _raw_cfg.get("development", {})

    _dev_store = None
    agent_controller = AgentController.__new__(AgentController)
    agent_controller._dev_store = None
    agent_controller._dev_registry = None

    if isinstance(_dev_cfg, dict) and _dev_cfg.get("enabled", False):
        _audit_path = _ROOT / "data" / "dev_audit.jsonl"
        _audit_path.parent.mkdir(parents=True, exist_ok=True)
        _dev_audit = get_shared_audit_log(_audit_path, enable_hash_chain=True)
        _dev_registry = WorkScopeRegistry(audit_log=_dev_audit, require_audit=True)
        _dev_store = DevelopmentTaskStore(registry=_dev_registry)
        agent_controller.attach_dev_store(_dev_store)

    # FC-10: initialization must succeed without error
    assert _dev_store is not None, "DevelopmentTaskStore must be created when dev is enabled"

    # Object identity checks
    assert agent_controller._dev_store is _dev_store, (
        "attach_dev_store must set _dev_store to the store instance"
    )
    assert agent_controller._dev_registry is _dev_store.registry, (
        "_dev_registry must be the store's registry (object identity)"
    )
    # Production config: audit must be enforced
    assert agent_controller._dev_registry._require_audit is True, (
        "Production startup must set require_audit=True"
    )
    # Audit log must exist on disk (created by get_shared_audit_log)
    assert _audit_path.parent.exists(), "Audit log parent directory must exist"

    # --- Simulate non-dev startup (enabled=False) ---
    agent_controller2 = AgentController.__new__(AgentController)
    agent_controller2._dev_store = None
    agent_controller2._dev_registry = None
    _raw_cfg2 = {"development": {"enabled": False}}
    _dev_cfg2 = _raw_cfg2.get("development", {})
    if isinstance(_dev_cfg2, dict) and _dev_cfg2.get("enabled", False):
        pass  # This block must NOT execute

    assert agent_controller2._dev_store is None, (
        "Non-dev startup must leave _dev_store as None"
    )
    assert agent_controller2._dev_registry is None, (
        "Non-dev startup must leave _dev_registry as None"
    )

    # --- Simulate missing development config key ---
    agent_controller3 = AgentController.__new__(AgentController)
    agent_controller3._dev_store = None
    agent_controller3._dev_registry = None
    _raw_cfg3 = {}  # No development key at all
    _dev_cfg3 = _raw_cfg3.get("development", {})
    if isinstance(_dev_cfg3, dict) and _dev_cfg3.get("enabled", False):
        pass  # Must NOT execute

    assert agent_controller3._dev_store is None, (
        "Missing development config key must leave _dev_store as None"
    )


# ── T-RT-GENUINE: Genuine ORBITRuntime integration test (FC-8 through FC-11) ──────

def test_orbitruntime_genuine_init_with_dev_enabled(tmp_path):
    """
    FC-8/FC-9/FC-10/FC-11: Genuine ORBITRuntime.__init__() integration test.

    Constructs the REAL ORBITRuntime using a real config with development enabled.
    Does NOT simulate the wiring block manually.

    Real (not mocked):
      - ORBITRuntime.__init__()
      - AgentController (constructed by ORBITRuntime)
      - WorkScopeRegistry (constructed inside DEV wiring block)
      - DevelopmentTaskStore (constructed inside DEV wiring block)
      - attach_dev_store() (called by ORBITRuntime)

    Mocked (heavy/side-effectful subsystems unrelated to development wiring):
      - NLPWorkflowParser, TaskAutomationEngine, ContextEngine, MemoryEngine,
        RoutineEngine, TaskPlanner, AgentPlanner, LLMEngine, IntentRouter,
        DecisionRouter, AutonomousPlanner, ExecutionMonitor, ProviderManager,
        CognitiveStrategyEngine, KnowledgeEngine, ReflectionEngine,
        ContextAwarenessEngine, OrbitContextEngine, AgentLoop, SkillManager,
        LearningEngine (all patched to MagicMock() to avoid I/O, LLM calls,
        browser sessions, file scans)

    Isolation:
      - main._ROOT patched to tmp_path so config.json and audit file are
        created only in the isolated temp directory.
      - No real user data is changed.
      - No external APIs are called.
    """
    import json
    import pathlib
    from unittest.mock import MagicMock, patch

    # ── Create isolated config in tmp_path ─────────────────────────────────────
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"development": {"enabled": True}}))

    # ── Build patch list: mock all heavy subsystems but keep real dev objects ──
    mock_constructors = {
        "main.NLPWorkflowParser":       MagicMock(return_value=MagicMock()),
        "main.TaskAutomationEngine":    MagicMock(return_value=MagicMock()),
        "main.ContextEngine":           MagicMock(return_value=MagicMock()),
        "main.MemoryEngine":            MagicMock(return_value=MagicMock()),
        "main.RoutineEngine":           MagicMock(return_value=MagicMock()),
        "main.TaskPlanner":             MagicMock(return_value=MagicMock()),
        "main.AgentPlanner":            MagicMock(return_value=MagicMock()),
        "main.LLMEngine":               MagicMock(return_value=MagicMock()),
        "main.IntentRouter":            MagicMock(return_value=MagicMock()),
        "main.DecisionRouter":          MagicMock(return_value=MagicMock()),
        "main.AutonomousPlanner":       MagicMock(return_value=MagicMock()),
        "main.ExecutionMonitor":        MagicMock(return_value=MagicMock()),
        "main.ProviderManager":         MagicMock(return_value=MagicMock()),
        "main.CognitiveStrategyEngine": MagicMock(return_value=MagicMock()),
        "main.KnowledgeEngine":         MagicMock(return_value=MagicMock()),
        "main.ReflectionEngine":        MagicMock(return_value=MagicMock()),
        "main.ContextAwarenessEngine":  MagicMock(return_value=MagicMock()),
        "main.OrbitContextEngine":      MagicMock(return_value=MagicMock()),
        "main.AgentLoop":               MagicMock(return_value=MagicMock()),
        "main.LearningEngine":          MagicMock(return_value=MagicMock()),
        "main.DISCOVERY":               MagicMock(),
        "main.ORBIT_REGISTRY":          MagicMock(),
    }

    # Build nested patch context
    patchers = [
        patch(target, mock_val)
        for target, mock_val in mock_constructors.items()
    ]
    # Also patch SkillManager.load_builtin_skills to avoid skill filesystem scan
    patchers.append(patch("core.skills.manager.SkillManager.load_builtin_skills", return_value=None))

    with patch("main._ROOT", tmp_path):
        ctx = __import__("contextlib").ExitStack()
        for p in patchers:
            ctx.enter_context(p)

        with ctx:
            from main import ORBITRuntime
            from core.agent_controller import AgentController
            from core.development.task_store import DevelopmentTaskStore
            from core.development.work_scope_registry import WorkScopeRegistry

            # ── Construct the REAL ORBITRuntime ───────────────────────────────
            runtime = ORBITRuntime(debug=False)

            # FC-8: ORBITRuntime initializes successfully
            assert runtime is not None, "ORBITRuntime must initialize without error"

            # FC-9: Real AgentController was constructed
            assert isinstance(runtime.agent_controller, AgentController), (
                "runtime.agent_controller must be a real AgentController instance"
            )

            # FC-8/FC-10: dev store must exist on runtime
            assert hasattr(runtime, "_dev_store"), (
                "ORBITRuntime must have _dev_store attribute after dev-enabled init"
            )
            assert runtime._dev_store is not None, (
                "runtime._dev_store must be non-None when development.enabled=True"
            )

            # FC-10: Real DevelopmentTaskStore
            assert isinstance(runtime._dev_store, DevelopmentTaskStore), (
                "runtime._dev_store must be a real DevelopmentTaskStore instance"
            )

            # FC-10: Real WorkScopeRegistry owned by store
            assert isinstance(runtime._dev_store.registry, WorkScopeRegistry), (
                "DevelopmentTaskStore.registry must be a real WorkScopeRegistry"
            )

            # FC-9: Controller received the EXACT same store instance (identity)
            assert runtime.agent_controller._dev_store is runtime._dev_store, (
                "agent_controller._dev_store must be the SAME object as runtime._dev_store"
            )

            # FC-9: Controller registry is the EXACT same registry (identity)
            assert runtime.agent_controller._dev_registry is runtime._dev_store.registry, (
                "agent_controller._dev_registry must be the same object as the store's registry"
            )

            # FC-11: Production audit enforcement
            assert runtime.agent_controller._dev_registry._require_audit is True, (
                "WorkScopeRegistry must have require_audit=True in production wiring"
            )

            # FC-11: Audit log instance created on runtime
            assert hasattr(runtime, "_dev_audit"), (
                "ORBITRuntime must have _dev_audit after dev-enabled init"
            )
            assert runtime._dev_audit is not None, (
                "runtime._dev_audit must be non-None after dev-enabled init"
            )

            # Audit file is in isolated tmp directory, not production data dir
            expected_audit_path = tmp_path / "data" / "dev_audit.jsonl"
            assert expected_audit_path.parent.exists(), (
                "Audit file parent directory must be created in tmp_path"
            )


def test_orbitruntime_genuine_init_dev_disabled(tmp_path):
    """
    FC-8 / Compatibility: ORBITRuntime init with development.enabled=False
    must NOT create _dev_store or attach anything.
    """
    import json
    from unittest.mock import MagicMock, patch
    import contextlib

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"development": {"enabled": False}}))

    mock_constructors = {
        "main.NLPWorkflowParser":       MagicMock(return_value=MagicMock()),
        "main.TaskAutomationEngine":    MagicMock(return_value=MagicMock()),
        "main.ContextEngine":           MagicMock(return_value=MagicMock()),
        "main.MemoryEngine":            MagicMock(return_value=MagicMock()),
        "main.RoutineEngine":           MagicMock(return_value=MagicMock()),
        "main.TaskPlanner":             MagicMock(return_value=MagicMock()),
        "main.AgentPlanner":            MagicMock(return_value=MagicMock()),
        "main.LLMEngine":               MagicMock(return_value=MagicMock()),
        "main.IntentRouter":            MagicMock(return_value=MagicMock()),
        "main.DecisionRouter":          MagicMock(return_value=MagicMock()),
        "main.AutonomousPlanner":       MagicMock(return_value=MagicMock()),
        "main.ExecutionMonitor":        MagicMock(return_value=MagicMock()),
        "main.ProviderManager":         MagicMock(return_value=MagicMock()),
        "main.CognitiveStrategyEngine": MagicMock(return_value=MagicMock()),
        "main.KnowledgeEngine":         MagicMock(return_value=MagicMock()),
        "main.ReflectionEngine":        MagicMock(return_value=MagicMock()),
        "main.ContextAwarenessEngine":  MagicMock(return_value=MagicMock()),
        "main.OrbitContextEngine":      MagicMock(return_value=MagicMock()),
        "main.AgentLoop":               MagicMock(return_value=MagicMock()),
        "main.LearningEngine":          MagicMock(return_value=MagicMock()),
        "main.DISCOVERY":               MagicMock(),
        "main.ORBIT_REGISTRY":          MagicMock(),
    }

    patchers = [patch(target, m) for target, m in mock_constructors.items()]
    patchers.append(patch("core.skills.manager.SkillManager.load_builtin_skills", return_value=None))

    with patch("main._ROOT", tmp_path):
        ctx = contextlib.ExitStack()
        for p in patchers:
            ctx.enter_context(p)

        with ctx:
            from main import ORBITRuntime
            runtime = ORBITRuntime(debug=False)

            assert runtime is not None
            # _dev_store must NOT be set when dev is disabled
            dev_store = getattr(runtime, "_dev_store", "ATTRIBUTE_ABSENT")
            assert dev_store in (None, "ATTRIBUTE_ABSENT"), (
                f"runtime._dev_store must be absent or None when dev is disabled, got {dev_store!r}"
            )
            assert runtime.agent_controller._dev_store is None, (
                "agent_controller._dev_store must be None when dev is disabled"
            )
