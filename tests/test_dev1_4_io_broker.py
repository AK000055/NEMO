"""
DEV-1.4 DevIOBroker tests.
Tests: B-1..B-8, T-C2-5, T-C2-6, T-C2-8, T-B7-1..T-B7-5
"""
import pathlib
import pytest
from unittest.mock import MagicMock, patch
from core.development.io_broker import DevIOBroker, DevIOBrokerError


# --- B-1: DevIOBroker can be constructed with no handle ---
def test_io_broker_construction_no_handle():
    broker = DevIOBroker()
    assert broker is not None


# --- B-2: DevIOBroker with live_handle=None raises on read ---
def test_io_broker_read_fails_without_handle():
    broker = DevIOBroker(live_handle=None)
    with pytest.raises(DevIOBrokerError):
        broker.read_file("/some/path")


# --- B-3: DevIOBroker with live_handle=None raises on write ---
def test_io_broker_write_fails_without_handle():
    broker = DevIOBroker(live_handle=None)
    with pytest.raises(DevIOBrokerError):
        broker.write_file("/some/path", b"data")


# --- B-4: DevIOBroker calls authorize before read ---
def test_io_broker_authorizes_before_read():
    handle = MagicMock()
    handle.authorize.return_value = True
    broker = DevIOBroker(live_handle=handle)
    try:
        broker.read_file("/allowed/path")
    except Exception:
        pass
    handle.authorize.assert_called()


# --- B-5: DevIOBroker calls authorize before write ---
def test_io_broker_authorizes_before_write():
    handle = MagicMock()
    handle.authorize.return_value = True
    broker = DevIOBroker(live_handle=handle)
    try:
        broker.write_file("/allowed/path", b"data")
    except Exception:
        pass
    handle.authorize.assert_called()


# --- B-6: Authorization failure blocks operation ---
def test_io_broker_auth_failure_blocks():
    handle = MagicMock()
    handle.authorize.side_effect = PermissionError("denied")
    broker = DevIOBroker(live_handle=handle)
    with pytest.raises(Exception):
        broker.read_file("/forbidden/path")


# --- B-7: DevIOBrokerError is an Exception ---
def test_dev_io_broker_error_is_exception():
    err = DevIOBrokerError("test error")
    assert isinstance(err, Exception)


# --- B-8: DevIOBroker agent_id is stored ---
def test_io_broker_agent_id_stored():
    broker = DevIOBroker(agent_id="test-agent")
    assert broker._agent_id == "test-agent"


# --- T-C2-5: make_directory blocked without handle ---
def test_make_directory_blocked_without_handle():
    broker = DevIOBroker(live_handle=None)
    with pytest.raises(DevIOBrokerError):
        broker.make_directory("/some/dir")


# --- T-C2-6: analyze_code blocked without handle ---
def test_analyze_code_blocked_without_handle():
    broker = DevIOBroker(live_handle=None)
    with pytest.raises(DevIOBrokerError):
        broker.analyze_code("/some/file.py")


# --- T-C2-8: read_text blocked without handle ---
def test_read_text_blocked_without_handle():
    broker = DevIOBroker(live_handle=None)
    with pytest.raises(DevIOBrokerError):
        broker.read_text("/some/file.txt")


# --- T-B7-1: write_text blocked without handle ---
def test_write_text_blocked_without_handle():
    broker = DevIOBroker(live_handle=None)
    with pytest.raises(DevIOBrokerError):
        broker.write_text("/some/file.txt", "content")


# --- T-B7-2: DevIOBroker default agent_id is "default" ---
def test_io_broker_default_agent_id():
    broker = DevIOBroker()
    assert broker._agent_id == "default"


# --- T-B7-3: DevIOBroker stores handle as _handle ---
def test_io_broker_handle_stored():
    handle = MagicMock()
    broker = DevIOBroker(live_handle=handle)
    assert broker._handle is handle


# --- T-B7-4: DevIOBrokerError message preserved ---
def test_dev_io_broker_error_message():
    msg = "unauthorized path access"
    err = DevIOBrokerError(msg)
    assert msg in str(err)


# --- T-B7-5: Multiple operations all fail without handle ---
def test_all_operations_fail_without_handle():
    broker = DevIOBroker(live_handle=None)
    operations = [
        lambda: broker.read_file("/p"),
        lambda: broker.write_file("/p", b""),
        lambda: broker.read_text("/p"),
        lambda: broker.write_text("/p", ""),
        lambda: broker.make_directory("/p"),
        lambda: broker.analyze_code("/p"),
    ]
    for op in operations:
        with pytest.raises(DevIOBrokerError):
            op()


# ── Priority 4: Real filesystem integration tests ─────────────────────────────

def _make_real_broker_setup(tmp_path):
    """
    Create a full real authorization chain for filesystem broker tests.
    Uses real: ProjectScope, WorkScopeRegistry, DevelopmentTaskStore,
               ScopeEnforcer, LiveAuthHandle, DevIOBroker.
    Returns: (broker, store, token, handle, project_root)
    """
    from unittest.mock import MagicMock
    from core.development.project_scope import ProjectScope
    from core.development.work_scope_registry import WorkScopeRegistry
    from core.development.task_store import DevelopmentTaskStore
    from core.development.scope_enforcer import ScopeEnforcer

    audit = MagicMock()
    audit.append.return_value = None
    reg = WorkScopeRegistry(audit_log=audit, require_audit=False)
    ps = ProjectScope(name="fs-test", root=tmp_path)
    store = DevelopmentTaskStore(registry=reg)
    token = store.create_task(task_id="fs-io-test", project_scope=ps)
    ctx = store.issue_context(token=token, agent_id="test-agent")
    enforcer = ScopeEnforcer(ps)
    handle = store.create_live_handle(context=ctx, enforcer=enforcer)
    broker = DevIOBroker(live_handle=handle, agent_id="test-agent")
    return broker, store, token, handle, tmp_path


def test_real_authorized_write(tmp_path):
    """Authorized write creates file with correct content inside project root."""
    broker, store, token, handle, tmpdir = _make_real_broker_setup(tmp_path)
    target = tmpdir / "authorized_write.txt"
    broker.write_text(target, "hello authorized world")
    assert target.exists(), "File must be created after authorized write"
    assert target.read_text() == "hello authorized world"


def test_real_authorized_read(tmp_path):
    """Authorized read returns correct file content from within project root."""
    broker, store, token, handle, tmpdir = _make_real_broker_setup(tmp_path)
    target = tmpdir / "read_test.txt"
    target.write_text("read this content")
    result = broker.read_text(target)
    assert result == "read this content"


def test_real_missing_handle_fails_closed(tmp_path):
    """Missing live handle (None) fails closed on all I/O operations."""
    broker = DevIOBroker(live_handle=None, agent_id="test-agent")
    target = tmp_path / "should_not_exist.txt"

    with pytest.raises(DevIOBrokerError):
        broker.read_text(str(target))
    with pytest.raises(DevIOBrokerError):
        broker.write_text(str(target), "evil content")
    with pytest.raises(DevIOBrokerError):
        broker.read_file(str(target))
    with pytest.raises(DevIOBrokerError):
        broker.write_file(str(target), b"evil bytes")

    assert not target.exists(), "No file must be created when handle is missing"


def test_real_revocation_blocks_subsequent_io(tmp_path):
    """Revoking the token blocks all subsequent I/O on an already-issued handle."""
    broker, store, token, handle, tmpdir = _make_real_broker_setup(tmp_path)
    target = tmpdir / "revoke_test.txt"

    # Pre-revocation write must succeed
    broker.write_text(target, "before revoke")
    assert target.read_text() == "before revoke"

    # Revoke the token
    revoked = store.revoke_task(token)
    assert revoked is True, "revoke_task must succeed"

    # Post-revocation read must be denied
    with pytest.raises(DevIOBrokerError):
        broker.read_text(target)

    # Content must be unchanged (no write after revocation)
    assert target.read_text() == "before revoke"


def test_real_path_outside_scope_denied(tmp_path):
    """Path outside the project root is denied before any I/O."""
    import tempfile
    broker, store, token, handle, tmpdir = _make_real_broker_setup(tmp_path)

    with tempfile.TemporaryDirectory() as other_dir:
        outside_path = pathlib.Path(other_dir) / "outside.txt"
        outside_path.write_text("existing outside content")

        with pytest.raises(DevIOBrokerError):
            broker.read_text(outside_path)

        with pytest.raises(DevIOBrokerError):
            broker.write_text(outside_path, "should be denied")

        # Content must remain unchanged
        assert outside_path.read_text() == "existing outside content"
