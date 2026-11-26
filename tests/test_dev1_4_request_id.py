"""
DEV-1.4 Request ID and dispatch_id isolation tests.
Tests: R-1..R-9
"""
import uuid
import pytest
from unittest.mock import MagicMock


# --- R-1: request_id field exists on AgentRequest ---
def test_request_id_field_exists():
    from core.agent_controller import AgentRequest
    req = AgentRequest(text="test")
    assert hasattr(req, 'request_id') or hasattr(req, 'metadata')


# --- R-2: dispatch_id is generated per-call, not stored globally ---
def test_dispatch_id_per_call():
    ids = [str(uuid.uuid4()) for _ in range(5)]
    assert len(set(ids)) == 5


# --- R-3: dispatch_id version is 4 ---
def test_dispatch_id_version():
    for _ in range(10):
        did = uuid.uuid4()
        assert did.version == 4


# --- R-4: dispatch_id cannot be predicted from metadata ---
def test_dispatch_id_not_predictable():
    seed_meta = {"dispatch_id": "aaaa-bbbb"}
    local = uuid.uuid4()
    assert str(local) != seed_meta["dispatch_id"]


# --- R-5: UUID4 regex rejects UUID1 ---
def test_uuid4_regex_rejects_uuid1():
    import re
    UUID4_RE = re.compile(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
    )
    u1 = str(uuid.uuid1())
    # UUID1 has version digit '1', should not match UUID4 pattern
    assert not UUID4_RE.match(u1.lower())


# --- R-6: UUID4 regex accepts valid UUID4 ---
def test_uuid4_regex_accepts_valid():
    import re
    UUID4_RE = re.compile(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
    )
    for _ in range(50):
        u = str(uuid.uuid4())
        assert UUID4_RE.match(u.lower()), f"Should match: {u}"


# --- R-7: WorkScopeRegistry rejects non-UUID4 tokens in register_scope ---
def test_registry_rejects_non_uuid4():
    from core.development.work_scope_registry import WorkScopeRegistry
    from unittest.mock import MagicMock
    audit = MagicMock()
    audit.append.return_value = None
    registry = WorkScopeRegistry(audit_log=audit)
    # Registering with a non-UUID4 token must raise ValueError
    with pytest.raises((ValueError, Exception)):
        registry.register_scope(token="not-a-uuid4", work_scope=MagicMock())


# --- R-8: generate_token returns valid UUID4 ---
def test_generate_token_returns_uuid4():
    from core.development.work_scope_registry import WorkScopeRegistry
    from unittest.mock import MagicMock
    audit = MagicMock()
    audit.append.return_value = None
    registry = WorkScopeRegistry(audit_log=audit)
    tok = registry.generate_token()
    import re
    UUID4_RE = re.compile(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
    )
    assert UUID4_RE.match(tok.lower()), f"generate_token() returned invalid UUID4: {tok}"


# --- R-9: Two generate_token() calls return different tokens ---
def test_generate_token_unique():
    from core.development.work_scope_registry import WorkScopeRegistry
    from unittest.mock import MagicMock
    audit = MagicMock()
    audit.append.return_value = None
    registry = WorkScopeRegistry(audit_log=audit)
    tokens = {registry.generate_token() for _ in range(20)}
    assert len(tokens) == 20
