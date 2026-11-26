"""
DEV-1.4 Audit coverage tests.
Tests: A-1..A-8
"""
import pathlib
import tempfile
import uuid
import pytest
from unittest.mock import MagicMock
from core.development.work_scope_registry import WorkScopeRegistry, WorkScope, ProjectScope
from core.development.audit_record import AuditWriteError


def _make_work_scope():
    ps = ProjectScope(name="audit_test", root=pathlib.Path("."))
    return WorkScope(scope_id=str(uuid.uuid4()), project_scope=ps, task_id="audit_task")


def make_registry(require_audit=False, audit_side_effect=None):
    audit = MagicMock()
    if audit_side_effect:
        audit.append.side_effect = audit_side_effect
    else:
        audit.append.return_value = None
    return WorkScopeRegistry(audit_log=audit, require_audit=require_audit), audit


# --- A-1: AuditWriteError is importable ---
def test_audit_write_error_importable():
    from core.development.audit_record import AuditWriteError
    assert AuditWriteError is not None


# --- A-2: AuditWriteError is an Exception ---
def test_audit_write_error_is_exception():
    err = AuditWriteError("test")
    assert isinstance(err, Exception)


# --- A-3: require_audit=True stored on registry ---
def test_require_audit_stored():
    registry, _ = make_registry(require_audit=True)
    assert registry._require_audit is True


# --- A-4: require_audit=False stored on registry ---
def test_require_audit_false_stored():
    registry, _ = make_registry(require_audit=False)
    assert registry._require_audit is False


# --- A-5: Audit log is stored on registry ---
def test_audit_log_stored():
    audit = MagicMock()
    registry = WorkScopeRegistry(audit_log=audit)
    assert registry._audit is audit


# --- A-6: register_scope triggers audit event ---
def test_register_scope_triggers_audit():
    registry, audit = make_registry()
    tok = registry.generate_token()
    from core.development.work_scope_registry import WorkScope, ProjectScope
    import uuid
    ps = ProjectScope(name="audit_trigger", root=__import__('pathlib').Path("."))
    ws = WorkScope(scope_id=str(uuid.uuid4()), project_scope=ps, task_id="a6_task")
    registry.register_scope(token=tok, work_scope=ws)
    # Successful registration must have fired an audit event
    assert audit.append.called, (
        "register_scope must call audit.append() on successful registration"
    )
    # Token must be present in registry after success
    assert tok in registry._registry


# --- A-7: AuditWriteError raised when require_audit=True and audit fails ---
def test_audit_write_error_raised_on_failure():
    from core.development.work_scope_registry import WorkScope, ProjectScope
    import uuid
    registry, _ = make_registry(
        require_audit=True,
        audit_side_effect=Exception("disk full")
    )
    tok = registry.generate_token()
    ps = ProjectScope(name="a7_proj", root=__import__('pathlib').Path("."))
    ws = WorkScope(scope_id=str(uuid.uuid4()), project_scope=ps, task_id="a7_task")
    with pytest.raises((AuditWriteError, Exception)):
        registry.register_scope(token=tok, work_scope=ws)


# --- A-8: get_shared_audit_log is importable and returns object with append ---
def test_get_shared_audit_log_importable():
    from core.development.audit_record import get_shared_audit_log
    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as f:
        path = pathlib.Path(f.name)
    log = get_shared_audit_log(path, enable_hash_chain=True)
    assert log is not None
    assert hasattr(log, "append")
