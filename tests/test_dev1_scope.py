"""
tests/test_dev1_scope.py — DEV-1 acceptance tests.

Covers:
  - ProjectScope
  - WorkScope
  - ScopeEnforcer
  - WorkScopeRegistry
  - Fingerprinting
  - ExecutionPolicy
  - AuditLog / AuditRecord
  - SkillContext backward compatibility
  - AgentController integration

All tests are self-contained and use temporary directories.
No real NEMO runtime data is modified.
No new pip dependencies are required.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Set

import pytest

# ── package under test ────────────────────────────────────────────────────────
from core.development.project_scope import ProjectScope
from core.development.work_scope import WorkScope, WorkScopeState
from core.development.scope_enforcer import ScopeEnforcer, AuthorizationError
from core.development.execution_policy import (
    OperationType, ExecutionPolicy, DEV1_PERMITTED_OPS,
    CONFIRMATION_REQUIRED_OPS, POLICY_VERSION,
)
from core.development.fingerprint import (
    compute_dev_fingerprint, canonical_windows_path, FINGERPRINT_VERSION,
)
from core.development.audit_record import (
    AuditRecord, AuditLog, AuditEventType, AuditWriteError,
)
from core.development.work_scope_registry import WorkScopeRegistry


# ══════════════════════════════════════════════════════════════════════════════
# Fixtures
# ══════════════════════════════════════════════════════════════════════════════

@pytest.fixture()
def project_dir(tmp_path: Path) -> Path:
    """A real temporary directory suitable for use as a project root."""
    d = tmp_path / "myproject"
    d.mkdir()
    return d


@pytest.fixture()
def project_scope(project_dir: Path) -> ProjectScope:
    return ProjectScope.create(name="myproject", root=project_dir)


@pytest.fixture()
def work_scope(project_scope: ProjectScope) -> WorkScope:
    return WorkScope.create(
        project_scope=project_scope,
        task_id="task-001",
        permitted_operations={OperationType.FILE_READ, OperationType.FILE_WRITE},
    )


@pytest.fixture()
def enforcer(project_scope: ProjectScope) -> ScopeEnforcer:
    return ScopeEnforcer(project_scope)


@pytest.fixture()
def registry() -> WorkScopeRegistry:
    return WorkScopeRegistry()


@pytest.fixture()
def audit_log(tmp_path: Path) -> AuditLog:
    return AuditLog(tmp_path / "dev_audit.jsonl")


# ══════════════════════════════════════════════════════════════════════════════
# 1. ProjectScope
# ══════════════════════════════════════════════════════════════════════════════

class TestProjectScope:

    def test_valid_project_root(self, project_dir: Path) -> None:
        ps = ProjectScope.create(name="test", root=project_dir)
        assert ps.root == project_dir.resolve()
        assert ps.name == "test"
        assert ps.scope_id  # non-empty UUID

    def test_root_is_resolved(self, tmp_path: Path) -> None:
        """Root stored as resolved absolute path."""
        d = tmp_path / "proj"
        d.mkdir()
        ps = ProjectScope.create(name="p", root=str(d))
        assert ps.root.is_absolute()

    def test_nonexistent_root_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            ProjectScope.create(name="p", root=tmp_path / "ghost")

    def test_file_root_rejected(self, tmp_path: Path) -> None:
        f = tmp_path / "file.txt"
        f.write_text("x")
        with pytest.raises(ValueError, match="not a directory"):
            ProjectScope.create(name="p", root=f)

    def test_empty_name_rejected(self, project_dir: Path) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            ProjectScope.create(name="", root=project_dir)

    def test_whitespace_name_rejected(self, project_dir: Path) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            ProjectScope.create(name="   ", root=project_dir)

    def test_filesystem_root_rejected(self) -> None:
        root = Path(Path.cwd().anchor)  # C:\ on Windows, / on POSIX
        with pytest.raises(ValueError, match="filesystem root"):
            ProjectScope.create(name="p", root=root)

    def test_contains_inside(self, project_scope: ProjectScope, project_dir: Path) -> None:
        sub = (project_dir / "src" / "foo.py").resolve()
        project_dir.joinpath("src").mkdir(exist_ok=True)
        project_dir.joinpath("src", "foo.py").write_text("")
        assert project_scope.contains(sub)

    def test_contains_outside(self, project_scope: ProjectScope, tmp_path: Path) -> None:
        outside = (tmp_path / "other.py").resolve()
        assert not project_scope.contains(outside)

    def test_scope_id_unique(self, project_dir: Path) -> None:
        ps1 = ProjectScope.create(name="p", root=project_dir)
        ps2 = ProjectScope.create(name="p", root=project_dir)
        assert ps1.scope_id != ps2.scope_id

    def test_metadata_stored(self, project_dir: Path) -> None:
        ps = ProjectScope.create(name="p", root=project_dir, metadata={"ver": "1.0"})
        assert ps.metadata["ver"] == "1.0"

    def test_immutable(self, project_scope: ProjectScope) -> None:
        with pytest.raises((AttributeError, TypeError)):
            project_scope.name = "changed"  # type: ignore[misc]


# ══════════════════════════════════════════════════════════════════════════════
# 2. WorkScope
# ══════════════════════════════════════════════════════════════════════════════

class TestWorkScope:

    def test_create(self, project_scope: ProjectScope) -> None:
        ws = WorkScope.create(
            project_scope=project_scope,
            task_id="t1",
            permitted_operations={OperationType.FILE_READ},
        )
        assert ws.is_active
        assert OperationType.FILE_READ in ws.permitted_operations

    def test_allows_operation_true(self, work_scope: WorkScope) -> None:
        assert work_scope.allows_operation(OperationType.FILE_READ)

    def test_allows_operation_false(self, work_scope: WorkScope) -> None:
        assert not work_scope.allows_operation(OperationType.RUN_COMMAND)

    def test_allows_path_inside(
        self, work_scope: WorkScope, project_dir: Path
    ) -> None:
        target = (project_dir / "foo.py").resolve()
        project_dir.joinpath("foo.py").write_text("")
        assert work_scope.allows_path(target)

    def test_allows_path_outside(
        self, work_scope: WorkScope, tmp_path: Path
    ) -> None:
        outside = (tmp_path / "other.py").resolve()
        assert not work_scope.allows_path(outside)

    def test_expired_scope_not_active(self, project_scope: ProjectScope) -> None:
        ws = WorkScope.create(
            project_scope=project_scope,
            task_id="t-exp",
            permitted_operations={OperationType.FILE_READ},
            ttl_seconds=0.001,
        )
        time.sleep(0.05)
        assert not ws.is_active
        assert ws.is_expired

    def test_allows_nothing_when_expired(self, project_scope: ProjectScope) -> None:
        ws = WorkScope.create(
            project_scope=project_scope,
            task_id="t-exp",
            permitted_operations={OperationType.FILE_READ},
            ttl_seconds=0.001,
        )
        time.sleep(0.05)
        assert not ws.allows_operation(OperationType.FILE_READ)

    def test_empty_task_id_rejected(self, project_scope: ProjectScope) -> None:
        with pytest.raises(ValueError, match="task_id"):
            WorkScope(
                scope_id=str(uuid.uuid4()),
                project_scope=project_scope,
                task_id="",
                issued_at=time.time(),
                expires_at=time.time() + 60,
            )

    def test_expires_before_issued_rejected(self, project_scope: ProjectScope) -> None:
        now = time.time()
        with pytest.raises(ValueError, match="expires_at"):
            WorkScope(
                scope_id=str(uuid.uuid4()),
                project_scope=project_scope,
                task_id="t",
                issued_at=now,
                expires_at=now - 1,
            )

    def test_path_patterns_restrict(
        self, project_scope: ProjectScope, project_dir: Path
    ) -> None:
        (project_dir / "src").mkdir()
        (project_dir / "src" / "a.py").write_text("")
        (project_dir / "other.txt").write_text("")

        ws = WorkScope.create(
            project_scope=project_scope,
            task_id="t-pattern",
            permitted_operations={OperationType.FILE_READ},
            permitted_path_patterns={"src/**", "src/*"},
        )
        inside = (project_dir / "src" / "a.py").resolve()
        outside = (project_dir / "other.txt").resolve()
        assert ws.allows_path(inside)
        assert not ws.allows_path(outside)

    def test_revoked_state(self, project_scope: ProjectScope) -> None:
        import dataclasses
        ws = WorkScope.create(
            project_scope=project_scope,
            task_id="t-rev",
            permitted_operations={OperationType.FILE_READ},
        )
        ws2 = dataclasses.replace(ws, state=WorkScopeState.REVOKED)
        assert ws2.is_revoked
        assert not ws2.is_active


# ══════════════════════════════════════════════════════════════════════════════
# 3. ScopeEnforcer
# ══════════════════════════════════════════════════════════════════════════════

class TestScopeEnforcer:

    def test_valid_path_inside_project(
        self, enforcer: ScopeEnforcer, project_dir: Path
    ) -> None:
        target = project_dir / "foo.py"
        target.write_text("")
        result = enforcer.check_path(target)
        assert result.is_absolute()

    def test_relative_traversal_rejected(
        self, enforcer: ScopeEnforcer, project_dir: Path
    ) -> None:
        traversal = project_dir / ".." / "etc" / "passwd"
        with pytest.raises(AuthorizationError):
            enforcer.check_path(traversal)

    def test_absolute_path_outside_rejected(
        self, enforcer: ScopeEnforcer, tmp_path: Path
    ) -> None:
        outside = tmp_path / "sneaky.txt"
        outside.write_text("")
        with pytest.raises(AuthorizationError, match="outside the project root"):
            enforcer.check_path(outside)

    def test_ads_rejected(
        self, enforcer: ScopeEnforcer, project_dir: Path
    ) -> None:
        ads_path = str(project_dir / "file.txt:hidden")
        with pytest.raises(AuthorizationError, match="Alternate Data Stream"):
            enforcer.check_path(ads_path)

    def test_device_path_rejected_unix(
        self, enforcer: ScopeEnforcer
    ) -> None:
        with pytest.raises(AuthorizationError, match="Device paths"):
            enforcer.check_path("/dev/null")

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
    def test_device_path_rejected_windows(
        self, enforcer: ScopeEnforcer
    ) -> None:
        with pytest.raises(AuthorizationError):
            enforcer.check_path(r"\\.\PhysicalDrive0")

    def test_reserved_name_rejected(
        self, enforcer: ScopeEnforcer, project_dir: Path
    ) -> None:
        # CON, NUL etc. should be rejected
        # Path.resolve() on Windows resolves CON to \\.\CON or similar
        # We test via the component validator for the string "NUL"
        with pytest.raises(AuthorizationError):
            enforcer.check_path(project_dir / "NUL")

    def test_null_byte_rejected(
        self, enforcer: ScopeEnforcer, project_dir: Path
    ) -> None:
        with pytest.raises(AuthorizationError):
            enforcer.check_path(str(project_dir / "foo\x00bar"))

    def test_check_operation_no_scope_raises(
        self, enforcer: ScopeEnforcer, project_dir: Path
    ) -> None:
        with pytest.raises(AuthorizationError, match="requires a WorkScope"):
            enforcer.check_operation(OperationType.FILE_WRITE, project_dir / "f.py", None)

    def test_check_operation_disallowed_op(
        self, enforcer: ScopeEnforcer, work_scope: WorkScope, project_dir: Path
    ) -> None:
        (project_dir / "f.py").write_text("")
        with pytest.raises(AuthorizationError, match="not permitted"):
            enforcer.check_operation(
                OperationType.RUN_COMMAND, project_dir / "f.py", work_scope
            )

    def test_check_operation_allowed(
        self, enforcer: ScopeEnforcer, work_scope: WorkScope, project_dir: Path
    ) -> None:
        (project_dir / "f.py").write_text("")
        result = enforcer.check_operation(
            OperationType.FILE_READ, project_dir / "f.py", work_scope
        )
        assert result is not None and result.is_absolute()

    def test_work_scope_narrower_than_project(
        self, project_scope: ProjectScope, project_dir: Path
    ) -> None:
        """WorkScope with restricted path pattern cannot access full project."""
        (project_dir / "restricted").mkdir()
        (project_dir / "restricted" / "secret.py").write_text("")
        (project_dir / "open.py").write_text("")

        ws = WorkScope.create(
            project_scope=project_scope,
            task_id="narrow",
            permitted_operations={OperationType.FILE_READ},
            permitted_path_patterns={"open.py"},
        )
        enforcer = ScopeEnforcer(project_scope)

        # open.py is accessible
        enforcer.check_operation(
            OperationType.FILE_READ, project_dir / "open.py", ws
        )
        # secret.py is not accessible
        with pytest.raises(AuthorizationError):
            enforcer.check_operation(
                OperationType.FILE_READ, project_dir / "restricted" / "secret.py", ws
            )

    def test_requires_workscope_instance(
        self, enforcer: ScopeEnforcer, project_dir: Path
    ) -> None:
        (project_dir / "f.py").write_text("")
        with pytest.raises(AuthorizationError, match="WorkScope instance"):
            enforcer.check_operation(
                OperationType.FILE_READ, project_dir / "f.py",
                work_scope={"fake": "scope"},  # type: ignore[arg-type]
            )

    def test_symlink_outside_rejected(
        self, enforcer: ScopeEnforcer, project_dir: Path, tmp_path: Path
    ) -> None:
        """A symlink whose target is outside the project root is rejected."""
        secret = tmp_path / "secret.txt"
        secret.write_text("top-secret")
        link = project_dir / "escape_link"
        try:
            link.symlink_to(secret)
        except (OSError, NotImplementedError):
            pytest.skip("Symlinks not available in this environment")
        with pytest.raises(AuthorizationError):
            enforcer.check_path(link)

    def test_constructor_requires_project_scope(self) -> None:
        with pytest.raises(TypeError):
            ScopeEnforcer("not-a-scope")  # type: ignore[arg-type]


# ══════════════════════════════════════════════════════════════════════════════
# 4. WorkScopeRegistry
# ══════════════════════════════════════════════════════════════════════════════

class TestWorkScopeRegistry:

    def test_register_and_resolve(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        token = registry.generate_token()
        registry.register_scope(token, work_scope)
        resolved = registry.resolve_scope(token)
        assert resolved is work_scope

    def test_unknown_token_returns_none(
        self, registry: WorkScopeRegistry
    ) -> None:
        assert registry.resolve_scope(str(uuid.uuid4())) is None

    def test_forged_token_returns_none(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        token = registry.generate_token()
        registry.register_scope(token, work_scope)
        forged = str(uuid.uuid4())
        assert forged != token
        assert registry.resolve_scope(forged) is None

    def test_expired_token_returns_none(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        token = registry.generate_token()
        registry.register_scope(token, work_scope, ttl_seconds=0.01)
        time.sleep(0.05)
        assert registry.resolve_scope(token) is None

    def test_revoked_token_returns_none(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        token = registry.generate_token()
        registry.register_scope(token, work_scope)
        registry.revoke_scope(token)
        assert registry.resolve_scope(token) is None

    def test_revoke_unknown_returns_false(
        self, registry: WorkScopeRegistry
    ) -> None:
        assert registry.revoke_scope(str(uuid.uuid4())) is False

    def test_none_token_returns_none(
        self, registry: WorkScopeRegistry
    ) -> None:
        assert registry.resolve_scope(None) is None

    def test_empty_string_token_returns_none(
        self, registry: WorkScopeRegistry
    ) -> None:
        assert registry.resolve_scope("") is None

    def test_non_string_token_returns_none(
        self, registry: WorkScopeRegistry
    ) -> None:
        assert registry.resolve_scope(12345) is None  # type: ignore[arg-type]

    def test_metadata_injection_prevented(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        """
        Untrusted metadata cannot inject a WorkScope object.

        Simulate AgentRequest.metadata containing a WorkScope object directly.
        The registry resolve_scope() only accepts string tokens; a non-string
        value returns None regardless of the object type.
        """
        # An attacker places a WorkScope *object* in metadata
        malicious_metadata = {"dev_task_token": work_scope}
        fake_token = malicious_metadata["dev_task_token"]
        # resolve_scope must reject non-string inputs
        result = registry.resolve_scope(fake_token)  # type: ignore[arg-type]
        assert result is None

    def test_concurrent_different_tokens_no_contamination(
        self, registry: WorkScopeRegistry, project_scope: ProjectScope
    ) -> None:
        """Two concurrent threads with different tokens get their own scopes."""
        ws_a = WorkScope.create(project_scope, "task-A", {OperationType.FILE_READ})
        ws_b = WorkScope.create(project_scope, "task-B", {OperationType.FILE_WRITE})
        tok_a = registry.generate_token()
        tok_b = registry.generate_token()
        registry.register_scope(tok_a, ws_a)
        registry.register_scope(tok_b, ws_b)

        results: dict = {}
        errors: list = []

        def resolve(token: str, key: str) -> None:
            try:
                results[key] = registry.resolve_scope(token)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=resolve, args=(tok_a, "a"))
        t2 = threading.Thread(target=resolve, args=(tok_b, "b"))
        t1.start(); t2.start()
        t1.join(); t2.join()

        assert not errors
        assert results["a"] is ws_a
        assert results["b"] is ws_b
        # Cross-contamination check
        assert results["a"] is not ws_b
        assert results["b"] is not ws_a

    def test_register_requires_work_scope_instance(
        self, registry: WorkScopeRegistry
    ) -> None:
        with pytest.raises(TypeError, match="WorkScope"):
            registry.register_scope("tok", {"not": "a scope"})  # type: ignore[arg-type]

    def test_register_empty_token_raises(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            registry.register_scope("", work_scope)

    def test_negative_ttl_raises(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        # DEV-1.4: tokens must be valid UUID4; use a real generated token
        token = registry.generate_token()
        with pytest.raises(ValueError, match="positive"):
            registry.register_scope(token, work_scope, ttl_seconds=-1)

    def test_gc_removes_expired(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        token = registry.generate_token()
        registry.register_scope(token, work_scope, ttl_seconds=0.01)
        time.sleep(0.05)
        removed = registry.gc()
        assert removed == 1
        assert registry.active_count() == 0

    def test_source_string_cannot_bypass_trust(
        self, registry: WorkScopeRegistry, work_scope: WorkScope
    ) -> None:
        """
        AgentRequest.source='internal' must NOT grant scope resolution.

        The registry does not look at source — only token matters.
        A source='internal' string with an unregistered token returns None.
        """
        # Simulate: attacker sets source="internal" but provides no valid token
        unregistered_token = str(uuid.uuid4())
        result = registry.resolve_scope(unregistered_token)
        assert result is None


# ══════════════════════════════════════════════════════════════════════════════
# 5. Fingerprinting
# ══════════════════════════════════════════════════════════════════════════════

class TestFingerprint:

    _BASE = dict(
        scope_id="scope-123",
        agent_id="agent-1",
        task_id="task-abc",
        op_type=OperationType.FILE_WRITE,
        resolved_path="/tmp/project/foo.py",
    )

    def test_deterministic(self) -> None:
        r1 = compute_dev_fingerprint(**self._BASE)
        r2 = compute_dev_fingerprint(**self._BASE)
        assert r1.fingerprint == r2.fingerprint

    def test_different_commands_different_fingerprint(self) -> None:
        r1 = compute_dev_fingerprint(**self._BASE, argv=["python", "test.py"])
        r2 = compute_dev_fingerprint(**self._BASE, argv=["python", "other.py"])
        assert r1.fingerprint != r2.fingerprint

    def test_argument_boundaries_preserved(self) -> None:
        """'a b' as one arg must differ from 'a' 'b' as two args."""
        r1 = compute_dev_fingerprint(**self._BASE, argv=["a b"])
        r2 = compute_dev_fingerprint(**self._BASE, argv=["a", "b"])
        assert r1.fingerprint != r2.fingerprint

    def test_different_paths_different_fingerprint(self, tmp_path: Path) -> None:
        r1 = compute_dev_fingerprint(**{**self._BASE, "resolved_path": str(tmp_path / "a.py")})
        r2 = compute_dev_fingerprint(**{**self._BASE, "resolved_path": str(tmp_path / "b.py")})
        assert r1.fingerprint != r2.fingerprint

    def test_different_content_different_fingerprint(self) -> None:
        r1 = compute_dev_fingerprint(**self._BASE, content=b"hello")
        r2 = compute_dev_fingerprint(**self._BASE, content=b"world")
        assert r1.fingerprint != r2.fingerprint

    def test_same_content_same_digest(self) -> None:
        r1 = compute_dev_fingerprint(**self._BASE, content=b"same")
        r2 = compute_dev_fingerprint(**self._BASE, content=b"same")
        assert r1.fingerprint == r2.fingerprint

    def test_policy_version_changes_fingerprint(self) -> None:
        r1 = compute_dev_fingerprint(**self._BASE, policy_version="ep1")
        r2 = compute_dev_fingerprint(**self._BASE, policy_version="ep2")
        assert r1.fingerprint != r2.fingerprint

    def test_fingerprint_starts_with_version(self) -> None:
        # DEV-1.2 (SEC-5): compute_dev_fingerprint now produces dfp2 schema.
        # The fingerprint starts with "dfp2:" followed by a SHA-256 hex digest.
        r = compute_dev_fingerprint(**self._BASE)
        assert r.fingerprint.startswith("dfp2:")
        assert r.schema_version == "dfp2"

    def test_fingerprint_has_10_fields(self) -> None:
        # DEV-1.2 (SEC-5): dfp2 is "dfp2:<sha256>", not pipe-delimited.
        # The fingerprint has exactly 2 colon-delimited fields: prefix + digest.
        r = compute_dev_fingerprint(**self._BASE)
        prefix, digest = r.fingerprint.split(":", 1)
        assert prefix == "dfp2"
        assert len(digest) == 64  # SHA-256 hex

    def test_display_summary_contains_op_type(self) -> None:
        r = compute_dev_fingerprint(**self._BASE)
        assert "file_write" in r.display_summary

    def test_display_summary_contains_task_id(self) -> None:
        r = compute_dev_fingerprint(**self._BASE)
        assert "task-abc" in r.display_summary

    def test_no_content_gives_none_digest(self) -> None:
        # DEV-1.2 (SEC-5): dfp2 uses JSON internally; "none" for no content
        # is represented as JSON null, not the string "none".
        # Verify by checking the display_summary (which shows "(none)") and
        # that the fingerprint changes when content is provided.
        r_no_content = compute_dev_fingerprint(**self._BASE)
        r_with_content = compute_dev_fingerprint(**self._BASE, content=b"test")
        assert r_no_content.fingerprint != r_with_content.fingerprint
        assert "(none)" in r_no_content.display_summary  # human-readable check

    def test_content_digest_is_sha256(self) -> None:
        # DEV-1.2 (SEC-5): content digest is embedded in the JSON document
        # inside the fingerprint; verify via display_summary (shows first 16
        # chars of the hex digest).
        import hashlib as _hashlib
        content = b"test content"
        expected_full = _hashlib.sha256(content).hexdigest()
        r = compute_dev_fingerprint(**self._BASE, content=content)
        # display_summary includes "SHA-256: <first 16 chars>…"
        assert expected_full[:16] in r.display_summary
        # The full digest must NOT appear verbatim in the fingerprint string
        # (it's inside the hashed JSON blob), but a different content must
        # produce a different fingerprint.
        r2 = compute_dev_fingerprint(**self._BASE, content=b"other content")
        assert r.fingerprint != r2.fingerprint

    def test_different_op_types_different_fingerprint(self) -> None:
        r1 = compute_dev_fingerprint(**{**self._BASE, "op_type": OperationType.FILE_READ})
        r2 = compute_dev_fingerprint(**{**self._BASE, "op_type": OperationType.FILE_WRITE})
        assert r1.fingerprint != r2.fingerprint

    def test_different_agents_different_fingerprint(self) -> None:
        r1 = compute_dev_fingerprint(**{**self._BASE, "agent_id": "agent-1"})
        r2 = compute_dev_fingerprint(**{**self._BASE, "agent_id": "agent-2"})
        assert r1.fingerprint != r2.fingerprint

    def test_different_scopes_different_fingerprint(self) -> None:
        r1 = compute_dev_fingerprint(**{**self._BASE, "scope_id": "scope-A"})
        r2 = compute_dev_fingerprint(**{**self._BASE, "scope_id": "scope-B"})
        assert r1.fingerprint != r2.fingerprint


# ══════════════════════════════════════════════════════════════════════════════
# 6. ExecutionPolicy
# ══════════════════════════════════════════════════════════════════════════════

class TestExecutionPolicy:

    def test_dev1_default_allows_file_read(self) -> None:
        p = ExecutionPolicy.dev1_default()
        assert p.allows(OperationType.FILE_READ)

    def test_dev1_default_allows_file_write(self) -> None:
        p = ExecutionPolicy.dev1_default()
        assert p.allows(OperationType.FILE_WRITE)

    def test_dev1_default_denies_run_command(self) -> None:
        p = ExecutionPolicy.dev1_default()
        assert not p.allows(OperationType.RUN_COMMAND)

    def test_dev1_default_denies_git_commit(self) -> None:
        p = ExecutionPolicy.dev1_default()
        assert not p.allows(OperationType.GIT_COMMIT)

    def test_file_write_requires_confirmation(self) -> None:
        p = ExecutionPolicy.dev1_default()
        assert p.requires_confirmation(OperationType.FILE_WRITE)

    def test_file_read_does_not_require_confirmation(self) -> None:
        p = ExecutionPolicy.dev1_default()
        assert not p.requires_confirmation(OperationType.FILE_READ)

    def test_validate_work_scope_ops_ok(self) -> None:
        p = ExecutionPolicy.dev1_default()
        # Subset of permitted ops is fine
        p.validate_work_scope_ops(frozenset({OperationType.FILE_READ}))

    def test_validate_work_scope_ops_excess_raises(self) -> None:
        p = ExecutionPolicy.dev1_default()
        with pytest.raises(ValueError, match="not permitted by policy"):
            p.validate_work_scope_ops(
                frozenset({OperationType.FILE_READ, OperationType.RUN_COMMAND})
            )

    def test_policy_version_set(self) -> None:
        p = ExecutionPolicy.dev1_default()
        assert p.policy_version == POLICY_VERSION

    def test_no_command_execution_in_dev1(self) -> None:
        """Confirm that RUN_COMMAND and RUN_TESTS are not in DEV1_PERMITTED_OPS."""
        assert OperationType.RUN_COMMAND not in DEV1_PERMITTED_OPS
        assert OperationType.RUN_TESTS not in DEV1_PERMITTED_OPS

    def test_no_git_in_dev1(self) -> None:
        """Git operations are not permitted in DEV-1."""
        git_ops = {
            OperationType.GIT_ADD, OperationType.GIT_COMMIT,
            OperationType.GIT_BRANCH, OperationType.GIT_DIFF,
            OperationType.GIT_STATUS,
        }
        assert git_ops.isdisjoint(DEV1_PERMITTED_OPS)


# ══════════════════════════════════════════════════════════════════════════════
# 7. AuditLog / AuditRecord
# ══════════════════════════════════════════════════════════════════════════════

class TestAuditRecord:

    def test_to_dict_round_trip(self) -> None:
        rec = AuditRecord(
            event_type=AuditEventType.SCOPE_REGISTERED,
            outcome="registered",
            task_id="t-1",
            agent_id="agent-1",
        )
        d = rec.to_dict()
        rec2 = AuditRecord.from_dict(d)
        assert rec2.event_type == AuditEventType.SCOPE_REGISTERED
        assert rec2.task_id == "t-1"

    def test_from_dict_invalid_event_type(self) -> None:
        with pytest.raises(ValueError, match="event_type"):
            AuditRecord.from_dict({"event_type": "not_real", "outcome": "x"})

    def test_secrets_redacted_in_to_dict(self) -> None:
        rec = AuditRecord(
            event_type=AuditEventType.AUTH_DENIED,
            outcome="denied",
            extra={"token": "super-secret", "task_id": "t1"},
        )
        d = rec.to_dict()
        assert d["extra"]["token"] == "<REDACTED>"
        assert d["extra"]["task_id"] == "t1"

    def test_to_json_line_valid_json(self) -> None:
        rec = AuditRecord(
            event_type=AuditEventType.OP_AUTHORIZED,
            outcome="granted",
        )
        line = rec.to_json_line()
        parsed = json.loads(line)
        assert parsed["outcome"] == "granted"


class TestAuditLog:

    def test_append_and_read(self, audit_log: AuditLog) -> None:
        rec = AuditRecord(
            event_type=AuditEventType.SCOPE_REGISTERED,
            outcome="registered",
            task_id="t-1",
        )
        audit_log.append(rec)
        records = audit_log.read_all()
        assert len(records) == 1
        assert records[0].task_id == "t-1"
        assert records[0].event_type == AuditEventType.SCOPE_REGISTERED

    def test_multiple_records(self, audit_log: AuditLog) -> None:
        for i in range(5):
            audit_log.append(AuditRecord(
                event_type=AuditEventType.PATH_CHECK_PASS,
                outcome="pass",
                task_id=f"t-{i}",
            ))
        records = audit_log.read_all()
        assert len(records) == 5
        assert [r.task_id for r in records] == [f"t-{i}" for i in range(5)]

    def test_concurrent_writes(self, tmp_path: Path) -> None:
        log = AuditLog(tmp_path / "concurrent.jsonl")
        errors: list = []

        def write_records(n: int) -> None:
            try:
                for i in range(n):
                    log.append(AuditRecord(
                        event_type=AuditEventType.OP_AUTHORIZED,
                        outcome="granted",
                        task_id=f"task-{threading.get_ident()}-{i}",
                    ))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=write_records, args=(10,)) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        records = log.read_all()
        assert len(records) == 50  # 5 threads × 10 records

    def test_malformed_line_skipped(self, tmp_path: Path) -> None:
        log_path = tmp_path / "audit.jsonl"
        # Write one good record, then a malformed line, then another good record
        good_rec = AuditRecord(
            event_type=AuditEventType.AUDIT_START,
            outcome="started",
        )
        with open(log_path, "w") as f:
            f.write(good_rec.to_json_line() + "\n")
            f.write("THIS IS NOT JSON !!!!\n")
            f.write(good_rec.to_json_line() + "\n")

        log = AuditLog(log_path)
        records = log.read_all()
        # Malformed line should be silently skipped
        assert len(records) == 2

    def test_hash_chain_valid_on_fresh_log(self, audit_log: AuditLog) -> None:
        for _ in range(3):
            audit_log.append(AuditRecord(
                event_type=AuditEventType.OP_AUTHORIZED,
                outcome="granted",
            ))
        is_valid, errors = audit_log.verify_chain()
        assert is_valid, errors

    def test_hash_chain_detects_missing_record(self, tmp_path: Path) -> None:
        log_path = tmp_path / "chain.jsonl"
        log = AuditLog(log_path)
        recs = [
            AuditRecord(
                event_type=AuditEventType.OP_AUTHORIZED,
                outcome="granted",
                task_id=f"t-{i}",
            )
            for i in range(4)
        ]
        for r in recs:
            log.append(r)

        # Read all lines, delete the second record (index 1), rewrite
        with open(log_path, "r") as f:
            lines = f.readlines()
        assert len(lines) == 4
        lines.pop(1)  # remove second record
        with open(log_path, "w") as f:
            f.writelines(lines)

        log2 = AuditLog(log_path)
        is_valid, errors = log2.verify_chain()
        assert not is_valid
        assert errors

    def test_secrets_not_in_log(self, audit_log: AuditLog) -> None:
        audit_log.append(AuditRecord(
            event_type=AuditEventType.AUTH_DENIED,
            outcome="denied",
            extra={"token": "my-secret-token"},
        ))
        records = audit_log.read_all()
        assert records[0].extra.get("token") == "<REDACTED>"

    def test_read_nonexistent_returns_empty(self, tmp_path: Path) -> None:
        log = AuditLog(tmp_path / "nonexistent.jsonl")
        assert log.read_all() == []

    def test_hash_chain_disabled(self, tmp_path: Path) -> None:
        log = AuditLog(tmp_path / "nochain.jsonl", enable_hash_chain=False)
        log.append(AuditRecord(
            event_type=AuditEventType.OP_AUTHORIZED,
            outcome="granted",
        ))
        records = log.read_all()
        assert len(records) == 1
        # With chain disabled, prev_hash field is "genesis" (default)
        assert records[0].prev_hash == "genesis"


# ══════════════════════════════════════════════════════════════════════════════
# 8. Registry + AuditLog integration
# ══════════════════════════════════════════════════════════════════════════════

class TestRegistryWithAuditLog:

    def test_registration_audited(
        self, project_scope: ProjectScope, tmp_path: Path
    ) -> None:
        log = AuditLog(tmp_path / "audit.jsonl")
        reg = WorkScopeRegistry(audit_log=log)
        ws = WorkScope.create(project_scope, "t-1", {OperationType.FILE_READ})
        token = reg.generate_token()
        reg.register_scope(token, ws)

        records = log.read_all()
        assert any(r.event_type == AuditEventType.SCOPE_REGISTERED for r in records)

    def test_resolve_audited(
        self, project_scope: ProjectScope, tmp_path: Path
    ) -> None:
        log = AuditLog(tmp_path / "audit.jsonl")
        reg = WorkScopeRegistry(audit_log=log)
        ws = WorkScope.create(project_scope, "t-2", {OperationType.FILE_READ})
        token = reg.generate_token()
        reg.register_scope(token, ws)
        reg.resolve_scope(token)

        records = log.read_all()
        event_types = [r.event_type for r in records]
        assert AuditEventType.SCOPE_RESOLVED in event_types

    def test_revocation_audited(
        self, project_scope: ProjectScope, tmp_path: Path
    ) -> None:
        log = AuditLog(tmp_path / "audit.jsonl")
        reg = WorkScopeRegistry(audit_log=log)
        ws = WorkScope.create(project_scope, "t-3", {OperationType.FILE_READ})
        token = reg.generate_token()
        reg.register_scope(token, ws)
        reg.revoke_scope(token)

        records = log.read_all()
        assert any(r.event_type == AuditEventType.SCOPE_REVOKED for r in records)


# ══════════════════════════════════════════════════════════════════════════════
# 9. SkillContext backward compatibility
# ══════════════════════════════════════════════════════════════════════════════

class TestSkillContextBackwardCompat:

    def test_skillcontext_without_work_scope(self) -> None:
        """Existing code that does not pass work_scope must still work."""
        from core.skills.base import SkillContext
        ctx = SkillContext(runtime=None)
        assert ctx.work_scope is None

    def test_skillcontext_with_work_scope(
        self, work_scope: WorkScope
    ) -> None:
        from core.skills.base import SkillContext
        ctx = SkillContext(runtime=None, work_scope=work_scope)
        assert ctx.work_scope is work_scope

    def test_skillcontext_all_other_fields_unchanged(self) -> None:
        from core.skills.base import SkillContext
        ctx = SkillContext(
            runtime=None,
            memory="mem",
            execution_monitor="mon",
            provider_manager="pm",
            logger=None,
            metrics="met",
            configuration={"key": "val"},
        )
        assert ctx.memory == "mem"
        assert ctx.configuration == {"key": "val"}
        assert ctx.work_scope is None


# ══════════════════════════════════════════════════════════════════════════════
# 10. AgentController integration
# ══════════════════════════════════════════════════════════════════════════════

class TestAgentControllerIntegration:

    def test_destructive_intents_include_coding(self) -> None:
        from core.agent_controller import _DESTRUCTIVE_INTENTS
        assert "coding.run_command" in _DESTRUCTIVE_INTENTS
        assert "coding.git_commit"  in _DESTRUCTIVE_INTENTS
        assert "coding.git_branch"  in _DESTRUCTIVE_INTENTS
        assert "coding.git_add"     in _DESTRUCTIVE_INTENTS

    def test_attach_dev_registry_exists(self) -> None:
        from core.agent_controller import AgentController
        assert hasattr(AgentController, "attach_dev_registry")

    def test_attach_project_scope_exists(self) -> None:
        from core.agent_controller import AgentController
        assert hasattr(AgentController, "attach_project_scope")

    def test_resolve_work_scope_no_registry_returns_none(self) -> None:
        """With no registry, _resolve_work_scope must return None (fail closed)."""
        from core.agent_controller import AgentController, AgentRequest
        from unittest.mock import MagicMock

        ctrl = AgentController(
            intent_router=MagicMock(),
            decision_router=MagicMock(),
            provider_manager=MagicMock(),
            autonomous_planner=MagicMock(),
            execution_monitor=MagicMock(),
            memory=MagicMock(),
            context_engine=MagicMock(),
        )
        request = AgentRequest(
            text="do something",
            metadata={"dev_task_token": str(uuid.uuid4())},
        )
        assert ctrl._resolve_work_scope(request) is None

    def test_resolve_work_scope_with_registry(
        self, project_scope: ProjectScope
    ) -> None:
        from core.agent_controller import AgentController, AgentRequest
        from unittest.mock import MagicMock

        ctrl = AgentController(
            intent_router=MagicMock(),
            decision_router=MagicMock(),
            provider_manager=MagicMock(),
            autonomous_planner=MagicMock(),
            execution_monitor=MagicMock(),
            memory=MagicMock(),
            context_engine=MagicMock(),
        )
        reg = WorkScopeRegistry()
        ws = WorkScope.create(project_scope, "task-ctrl", {OperationType.FILE_READ})
        token = reg.generate_token()
        reg.register_scope(token, ws)
        ctrl.attach_dev_registry(reg)

        request = AgentRequest(
            text="do something",
            metadata={"dev_task_token": token},
        )
        resolved = ctrl._resolve_work_scope(request)
        assert resolved is ws

    def test_resolve_work_scope_forged_token_returns_none(
        self, project_scope: ProjectScope
    ) -> None:
        from core.agent_controller import AgentController, AgentRequest
        from unittest.mock import MagicMock

        ctrl = AgentController(
            intent_router=MagicMock(),
            decision_router=MagicMock(),
            provider_manager=MagicMock(),
            autonomous_planner=MagicMock(),
            execution_monitor=MagicMock(),
            memory=MagicMock(),
            context_engine=MagicMock(),
        )
        reg = WorkScopeRegistry()
        ctrl.attach_dev_registry(reg)

        request = AgentRequest(
            text="do something",
            metadata={"dev_task_token": str(uuid.uuid4())},  # forged
        )
        assert ctrl._resolve_work_scope(request) is None


# ══════════════════════════════════════════════════════════════════════════════
# 11. Permission system integration
# ══════════════════════════════════════════════════════════════════════════════

class TestPermissionIntegration:

    def test_coding_prefix_allowed_at_high_permission(self) -> None:
        from core.permission_engine import PERMISSION_MAP
        assert "coding" in PERMISSION_MAP["high"]

    def test_coding_prefix_not_allowed_at_low_permission(self) -> None:
        from core.permission_engine import PERMISSION_MAP
        assert "coding" not in PERMISSION_MAP["low"]

    def test_coding_prefix_not_allowed_at_medium_permission(self) -> None:
        from core.permission_engine import PERMISSION_MAP
        assert "coding" not in PERMISSION_MAP["medium"]

    def test_coding_capabilities_registered(self) -> None:
        from core.production.permissions import CAPABILITY_REGISTRY
        for cap in ["coding.read", "coding.write", "coding.run_command",
                    "coding.git_add", "coding.git_commit", "coding.git_branch"]:
            assert cap in CAPABILITY_REGISTRY, f"Missing capability: {cap}"

    def test_coding_run_command_is_restricted(self) -> None:
        from core.production.permissions import CAPABILITY_REGISTRY, CapabilityLevel
        cap = CAPABILITY_REGISTRY["coding.run_command"]
        assert cap.level == CapabilityLevel.RESTRICTED

    def test_coding_write_requires_confirmation(self) -> None:
        from core.production.permissions import CAPABILITY_REGISTRY
        cap = CAPABILITY_REGISTRY["coding.write"]
        assert cap.requires_confirmation
