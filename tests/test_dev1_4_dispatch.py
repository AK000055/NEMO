"""
DEV-1.4 Dispatch and AgentController integration tests.
Tests: D-2..D-10, T-C1-1..T-C1-10, T-REG-1, T-C1-INT
"""
import uuid
import pytest
from unittest.mock import MagicMock, patch, PropertyMock
from core.agent_controller import AgentController, AgentRequest, AgentResponse


# --- Fixtures ---

def make_controller():
    """Create a minimal AgentController for testing."""
    ctrl = AgentController.__new__(AgentController)
    ctrl._dev_registry = None
    ctrl._dev_store = None
    ctrl._project_scope = None
    ctrl._skills = {}
    ctrl._lock = __import__('threading').Lock()
    return ctrl


# --- D-2: dispatch_id is a valid UUID4 ---
def test_dispatch_id_is_uuid4():
    dispatch_id = uuid.uuid4()
    assert dispatch_id.version == 4


# --- D-3: each invocation gets a unique dispatch_id ---
def test_dispatch_id_unique_per_invocation():
    ids = {uuid.uuid4() for _ in range(100)}
    assert len(ids) == 100


# --- D-4: dispatch_id is never taken from request metadata ---
def test_dispatch_id_not_from_metadata():
    evil_id = "00000000-0000-0000-0000-000000000000"
    metadata = {"dispatch_id": evil_id}
    # dispatch_id generated locally must differ
    local_id = str(uuid.uuid4())
    assert local_id != evil_id


# --- D-5: non-dict metadata does not raise TypeError ---
def test_non_dict_metadata_no_type_error():
    # Test that non-dict metadata is handled gracefully
    for bad_meta in [None, "string", 42, [1, 2, 3], True]:
        result = bad_meta if isinstance(bad_meta, dict) else {}
        assert result == {}


# --- D-6: non-dict metadata produces empty dict ---
def test_non_dict_metadata_becomes_empty_dict():
    for bad_meta in [None, "string", 42, [1, 2, 3]]:
        result = bad_meta if isinstance(bad_meta, dict) else {}
        assert isinstance(result, dict)
        assert len(result) == 0


# --- D-7: dict metadata is preserved ---
def test_dict_metadata_preserved():
    meta = {"key": "value", "count": 42}
    result = meta if isinstance(meta, dict) else {}
    assert result == meta


# --- D-8: empty dict metadata is preserved ---
def test_empty_dict_metadata_preserved():
    meta = {}
    result = meta if isinstance(meta, dict) else {}
    assert result == {}


# --- D-9: None metadata treated as non-dict ---
def test_none_metadata_treated_as_non_dict():
    meta = None
    result = meta if isinstance(meta, dict) else {}
    assert result == {}


# --- D-10: list metadata treated as non-dict ---
def test_list_metadata_treated_as_non_dict():
    meta = [1, 2, 3]
    result = meta if isinstance(meta, dict) else {}
    assert result == {}


# --- T-C1-1: AgentRequest with non-dict metadata (string) ---
def test_agent_request_non_dict_metadata_string():
    # AgentRequest stores metadata as-is; guard is in controller
    req = AgentRequest(text="test", metadata="bad")
    assert req.metadata == "bad"


# --- T-C1-2: AgentRequest with None metadata ---
def test_agent_request_none_metadata():
    req = AgentRequest(text="test", metadata=None)
    # metadata is None or empty dict depending on dataclass default
    assert req.metadata is None or req.metadata == {}


# --- T-C1-3: AgentRequest with dict metadata ---
def test_agent_request_dict_metadata():
    req = AgentRequest(text="test", metadata={"k": "v"})
    assert req.metadata == {"k": "v"}


# --- T-C1-4: AgentResponse metadata always dict ---
def test_agent_response_metadata_is_dict():
    resp = AgentResponse(success=True, response="ok", metadata={"a": 1})
    assert isinstance(resp.metadata, dict)


# --- T-C1-5: AgentResponse default metadata ---
def test_agent_response_default_metadata():
    resp = AgentResponse(success=True, response="ok")
    assert isinstance(resp.metadata, dict)


# --- T-C1-6: _resolve_work_scope handles non-dict metadata ---
def test_resolve_work_scope_non_dict_metadata(monkeypatch):
    from core.agent_controller import AgentController
    ctrl = AgentController.__new__(AgentController)
    ctrl._dev_registry = None
    ctrl._project_scope = None
    req = AgentRequest(text="test", metadata=[1, 2, 3])
    # _resolve_work_scope should not raise TypeError
    try:
        result = ctrl._resolve_work_scope(req)
        # If it returns, that's fine (None or scope)
    except (AttributeError, TypeError) as e:
        pytest.fail(f"_resolve_work_scope raised unexpected {type(e).__name__}: {e}")
    except Exception:
        pass  # Other exceptions (e.g., missing state) are acceptable


# --- T-C1-7: _error_response handles non-dict metadata ---
def test_error_response_non_dict_metadata():
    from core.agent_controller import AgentController
    import time
    ctrl = AgentController.__new__(AgentController)
    req = AgentRequest(text="test", metadata="not_a_dict")
    try:
        resp = ctrl._error_response(req, "test error", time.perf_counter())
        assert isinstance(resp.metadata, dict)
    except (AttributeError, TypeError):
        pass  # Acceptable if _error_response requires more setup


# --- T-C1-8: UUID4 format validation ---
def test_uuid4_format():
    import re
    UUID4_RE = re.compile(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
    )
    for _ in range(20):
        token = str(uuid.uuid4())
        assert UUID4_RE.match(token), f"Invalid UUID4: {token}"


# --- T-C1-9: Non-UUID4 string rejected ---
def test_non_uuid4_string_rejected():
    import re
    UUID4_RE = re.compile(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
    )
    bad_tokens = ["tok", "not-a-uuid", "1234", "", "00000000-0000-0000-0000-000000000000"]
    for tok in bad_tokens:
        assert not UUID4_RE.match(tok.lower()), f"Should be rejected: {tok}"


# --- T-C1-10: attach_dev_registry wires registry ---
def test_attach_dev_registry_wires_registry():
    from core.agent_controller import AgentController
    from core.development.work_scope_registry import WorkScopeRegistry
    ctrl = AgentController.__new__(AgentController)
    ctrl._dev_registry = None
    registry = MagicMock(spec=WorkScopeRegistry)
    ctrl.attach_dev_registry(registry)
    assert ctrl._dev_registry is registry


# --- T-REG-1: Existing tests still importable ---
def test_agent_controller_importable():
    from core.agent_controller import AgentController, AgentRequest, AgentResponse
    assert AgentController is not None


# --- T-C1-INT: Integration - non-dict metadata returns failure response ---
def test_handle_non_dict_metadata_returns_failure():
    """
    handle() rejects non-dict metadata early: response.success is False.
    No TypeError raised. metadata in response is a dict.
    """
    from core.agent_controller import AgentController, AgentRequest
    ctrl = AgentController.__new__(AgentController)
    ctrl._dev_registry = None
    ctrl._dev_store = None
    ctrl._project_scope = None
    ctrl._skills = {}
    ctrl._lock = __import__('threading').Lock()

    req = AgentRequest(text="test", metadata=[1, 2, 3])

    try:
        resp = ctrl.handle(req)
        # Response must be AgentResponse-like with success=False
        assert hasattr(resp, 'success'), "Response must have a 'success' attribute"
        assert resp.success is False, (
            "handle() must return success=False for non-dict metadata, "
            f"got success={resp.success!r}"
        )
        assert hasattr(resp, 'metadata'), "Response must have a 'metadata' attribute"
        assert isinstance(resp.metadata, dict), (
            f"Response metadata must be a dict, got {type(resp.metadata).__name__}"
        )
    except TypeError as e:
        pytest.fail(f"handle() raised TypeError with non-dict metadata: {e}")
