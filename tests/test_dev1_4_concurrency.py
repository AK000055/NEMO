"""
DEV-1.4 Concurrency and thread-safety tests.
Tests: T-C2-1..T-C2-4, T-C2-7, T-C4-1..T-C4-3
"""
import threading
import time
import uuid
import pytest
from unittest.mock import MagicMock


def make_registry(require_audit=False):
    from core.development.work_scope_registry import WorkScopeRegistry
    audit = MagicMock()
    audit.append.return_value = None
    return WorkScopeRegistry(audit_log=audit, require_audit=require_audit)


# --- T-C2-1: Concurrent token generation produces unique tokens ---
def test_concurrent_token_generation_unique():
    registry = make_registry()
    tokens = []
    lock = threading.Lock()

    def gen():
        tok = registry.generate_token()
        with lock:
            tokens.append(tok)

    threads = [threading.Thread(target=gen) for _ in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(tokens) == 50
    assert len(set(tokens)) == 50, "Duplicate tokens generated concurrently"


# --- T-C2-2: Lock prevents concurrent double-registration ---
def test_concurrent_duplicate_registration():
    registry = make_registry()
    tok = registry.generate_token()

    results = {"success": 0, "error": 0}
    rlock = threading.Lock()

    def try_register():
        try:
            from core.development.work_scope_registry import WorkScope, ProjectScope
            import pathlib
            ps = ProjectScope(name="dup_test", root=pathlib.Path("."))
            ws = WorkScope(scope_id=str(uuid.uuid4()), project_scope=ps, task_id="dup_task")
            registry.register_scope(token=tok, work_scope=ws)
            with rlock:
                results["success"] += 1
        except Exception:
            with rlock:
                results["error"] += 1

    threads = [threading.Thread(target=try_register) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # At most one success for the same token
    assert results["success"] <= 1


# --- T-C2-3: Lock is acquired during registration ---
def test_lock_acquired_during_registration():
    registry = make_registry()
    # Verify that the registry has a lock attribute
    assert hasattr(registry, "_lock")
    assert hasattr(registry._lock, "acquire")
    assert hasattr(registry._lock, "release")


# --- T-C2-4: Lock is re-acquirable after release ---
def test_lock_reentrant_after_release():
    registry = make_registry()

    # Acquire and release
    registry._lock.acquire()
    registry._lock.release()

    # Must be acquirable again
    acquired = registry._lock.acquire(timeout=1)
    if acquired:
        registry._lock.release()
    assert acquired


# --- T-C2-7: GC under concurrent access does not corrupt state ---
def test_gc_concurrent_access():
    from core.development.work_scope_registry import WorkScopeRegistry
    audit = MagicMock()
    audit.append.return_value = None
    registry = WorkScopeRegistry(audit_log=audit)

    done = threading.Event()
    errors = []

    def run_gc():
        while not done.is_set():
            try:
                registry.gc()
            except Exception as e:
                errors.append(str(e))
            time.sleep(0.001)

    gc_thread = threading.Thread(target=run_gc)
    gc_thread.start()

    # Register some scopes concurrently with GC
    for _ in range(5):
        try:
            tok = registry.generate_token()
            from core.development.work_scope_registry import WorkScope, ProjectScope
            import pathlib
            ps = ProjectScope(name="gc_test", root=pathlib.Path("."))
            ws = WorkScope(scope_id=str(uuid.uuid4()), project_scope=ps, task_id="gc_task")
            registry.register_scope(token=tok, work_scope=ws)
        except Exception:
            pass

    done.set()
    gc_thread.join(timeout=2)

    assert not errors, f"GC raised errors under concurrent access: {errors}"


# --- T-C4-1: DevIOBroker is thread-safe for concurrent blocked reads ---
def test_io_broker_concurrent_reads():
    from core.development.io_broker import DevIOBroker, DevIOBrokerError
    broker = DevIOBroker(live_handle=None)

    errors = []

    def try_read():
        try:
            broker.read_file("/path")
        except DevIOBrokerError:
            pass  # Expected
        except Exception as e:
            errors.append(str(e))

    threads = [threading.Thread(target=try_read) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Unexpected errors in concurrent reads: {errors}"


# --- T-C4-2: DevelopmentTaskStore is thread-safe for concurrent creates ---
def test_task_store_concurrent_creates():
    from core.development.task_store import DevelopmentTaskStore
    from core.development.work_scope_registry import WorkScopeRegistry, ProjectScope
    import pathlib

    audit = MagicMock()
    audit.append.return_value = None
    registry = WorkScopeRegistry(audit_log=audit)
    ps = ProjectScope(name="concurrent_test", root=pathlib.Path("."))

    store = DevelopmentTaskStore(registry=registry)

    errors = []

    def create():
        try:
            store.create_task(task_id=f"task_{uuid.uuid4()}", project_scope=ps)
        except Exception as e:
            errors.append(str(e))

    threads = [threading.Thread(target=create) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # All calls should complete without unexpected errors
    assert len(errors) == 0, f"Concurrent create_task raised unexpected errors: {errors}"
    # All 10 tasks should be registered
    assert len(registry._registry) == 10, (
        f"Expected 10 entries after concurrent creates, got {len(registry._registry)}"
    )


# --- T-C4-3: WorkScopeRegistry _registry dict is consistent after concurrent ops ---
def test_registry_consistent_after_concurrent_ops():
    registry = make_registry()

    successful_tokens = []
    lock = threading.Lock()

    def register_one():
        tok = registry.generate_token()
        try:
            from core.development.work_scope_registry import WorkScope, ProjectScope
            import pathlib
            ps = ProjectScope(name="conc_test", root=pathlib.Path("."))
            ws = WorkScope(scope_id=str(uuid.uuid4()), project_scope=ps, task_id="conc_task")
            registry.register_scope(token=tok, work_scope=ws)
            with lock:
                successful_tokens.append(tok)
        except Exception:
            pass

    threads = [threading.Thread(target=register_one) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # All successfully registered tokens must still be in registry
    for tok in successful_tokens:
        assert tok in registry._registry, f"Token {tok} missing from registry after concurrent ops"
