"""
tests/test_dev1_2_security.py — DEV-1.2 Security Closure Tests

Covers all DEV-1.2 requirements:
  SEC-3  — Trusted task, agent and request binding (DevTaskContext)
  SEC-4  — Immediate WorkScope revocation (LiveAuthHandle)
  SEC-5  — Canonical fingerprint serialization (dfp2 JSON schema)
  SEC-10 — Windows ADS path validation (all path components)
  AUDIT  — AuditLog multi-instance safety (get_shared_audit_log)

All tests use temporary directories and isolated objects.
No real NEMO runtime data is modified.
"""
from __future__ import annotations

import json
import pathlib
import tempfile
import threading
import time
import uuid
from typing import Set

import pytest

from core.development.project_scope import ProjectScope
from core.development.work_scope import WorkScope, WorkScopeState
from core.development.execution_policy import OperationType, POLICY_VERSION
from core.development.work_scope_registry import WorkScopeRegistry
from core.development.scope_enforcer import ScopeEnforcer, AuthorizationError
from core.development.dev_task_context import DevTaskContext
from core.development.live_auth_handle import LiveAuthHandle, LiveAuthError
from core.development.fingerprint import (
    compute_dev_fingerprint,
    compute_dev_fingerprint_legacy,
    FingerprintResult,
    FINGERPRINT_VERSION,
    FINGERPRINT_VERSION_LEGACY,
    canonical_windows_path,
)
from core.development.audit_record import (
    AuditLog, AuditRecord, AuditEventType, AuditWriteError,
    get_shared_audit_log, _canonical_log_path,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def tmp_project(tmp_path):
    """Return a ProjectScope rooted at a temporary directory."""
    return ProjectScope.create("test-project", tmp_path)


@pytest.fixture()
def registry():
    """Return an isolated WorkScopeRegistry (no audit log)."""
    return WorkScopeRegistry()


@pytest.fixture()
def registered_scope(tmp_project, registry):
    """
    Register a WorkScope and return (token, work_scope, registry, project).
    """
    token = registry.generate_token()
    ws = WorkScope.create(
        tmp_project,
        "task-test-001",
        {OperationType.FILE_READ, OperationType.FILE_WRITE},
    )
    registry.register_scope(token, ws)
    return token, ws, registry, tmp_project


@pytest.fixture()
def enforcer(tmp_project):
    return ScopeEnforcer(tmp_project)


# ═══════════════════════════════════════════════════════════════════════════════
# SEC-3 — Trusted task, agent and request binding
# ═══════════════════════════════════════════════════════════════════════════════

class TestDevTaskContext:
    """Unit tests for DevTaskContext construction and validation."""

    def test_construction_valid(self, registered_scope):
        token, ws, reg, proj = registered_scope
        ctx = reg.issue_task_context(token, agent_id="agent-A")
        assert ctx.task_id == ws.task_id
        assert ctx.project_id == proj.scope_id
        assert ctx.intended_agent_id == "agent-A"
        assert not ctx.is_expired

    def test_valid_for_correct_agent(self, registered_scope):
        token, ws, reg, proj = registered_scope
        ctx = reg.issue_task_context(token, agent_id="agent-A")
        assert ctx.is_valid_for("agent-A")

    def test_invalid_for_different_agent(self, registered_scope):
        """SEC-3 requirement 2: same token cannot be used by a different agent."""
        token, ws, reg, proj = registered_scope
        ctx = reg.issue_task_context(token, agent_id="agent-A")
        assert not ctx.is_valid_for("agent-B")

    def test_invalid_for_different_task_id(self, registered_scope):
        """SEC-3 requirement 3: different task cannot reuse another task's context."""
        token, ws, reg, proj = registered_scope
        ctx = reg.issue_task_context(token, agent_id="agent-A")
        # Context has task_id = ws.task_id; check against a different one
        assert not ctx.is_valid_for("agent-A", task_id="task-different-999")

    def test_invalid_for_different_project(self, registered_scope):
        """Project identity must match."""
        token, ws, reg, proj = registered_scope
        ctx = reg.issue_task_context(token, agent_id="agent-A")
        assert not ctx.is_valid_for("agent-A", project_id=str(uuid.uuid4()))

    def test_request_bound_context_matches_correct_request(self, registered_scope):
        """SEC-3 requirement 4: request binding works correctly."""
        token, ws, reg, proj = registered_scope
        req_id = str(uuid.uuid4())
        ctx = reg.issue_task_context(token, agent_id="agent-A", request_id=req_id)
        assert ctx.is_valid_for("agent-A", request_id=req_id)

    def test_request_bound_context_rejects_different_request(self, registered_scope):
        """SEC-3 requirement 4: different request cannot impersonate authorization."""
        token, ws, reg, proj = registered_scope
        req_id = str(uuid.uuid4())
        ctx = reg.issue_task_context(token, agent_id="agent-A", request_id=req_id)
        assert not ctx.is_valid_for("agent-A", request_id=str(uuid.uuid4()))

    def test_unbound_context_accepts_any_request(self, registered_scope):
        """Context with empty request_id is valid for any request."""
        token, ws, reg, proj = registered_scope
        ctx = reg.issue_task_context(token, agent_id="agent-A", request_id="")
        assert ctx.is_valid_for("agent-A", request_id=str(uuid.uuid4()))

    def test_expired_context_fails_closed(self, registered_scope):
        """SEC-3 requirement 9: expired context must fail closed."""
        token, ws, reg, proj = registered_scope
        ctx = reg.issue_task_context(token, agent_id="agent-A", ttl_seconds=0.001)
        time.sleep(0.05)
        assert ctx.is_expired
        assert not ctx.is_valid_for("agent-A")

    def test_invalid_context_fails_closed(self):
        """SEC-3 requirement 10: construction with invalid fields raises ValueError."""
        with pytest.raises(ValueError):
            DevTaskContext(
                context_id="",
                task_token=str(uuid.uuid4()),
                intended_agent_id="agent-A",
                task_id="task-1",
                project_id=str(uuid.uuid4()),
                issued_at=time.time(),
                expires_at=time.time() + 60,
            )

    def test_issue_task_context_on_unknown_token(self, registry):
        """SEC-3: unknown token cannot produce a valid context."""
        with pytest.raises(ValueError, match="unknown, expired"):
            registry.issue_task_context(str(uuid.uuid4()), agent_id="agent-A")

    def test_issue_task_context_on_revoked_token(self, registered_scope):
        """SEC-3: revoked token cannot produce a new context."""
        token, ws, reg, proj = registered_scope
        reg.revoke_scope(token)
        with pytest.raises(ValueError, match="unknown, expired"):
            reg.issue_task_context(token, agent_id="agent-A")

    def test_empty_agent_id_rejected(self, registered_scope):
        """SEC-3: blank agent_id must be rejected."""
        token, ws, reg, proj = registered_scope
        with pytest.raises(ValueError, match="agent_id"):
            reg.issue_task_context(token, agent_id="")


class TestSec3TrustBoundary:
    """Higher-level trust boundary tests: metadata, source, LLM inputs."""

    def test_metadata_cannot_create_authorization(self, registered_scope):
        """SEC-3 requirement 5: forged metadata cannot create authorization."""
        token, ws, reg, proj = registered_scope
        # Simulate what AgentController does: looks up token from metadata
        # A forged token (not registered) must resolve to None
        forged_token = str(uuid.uuid4())
        result = reg.resolve_scope(forged_token)
        assert result is None

    def test_source_internal_cannot_establish_trust(self, registered_scope):
        """SEC-3 requirement 6: source='internal' claim cannot establish trust."""
        token, ws, reg, proj = registered_scope
        # Even if someone passes source="internal" as metadata, without a valid
        # registered token the resolve returns None
        fake_metadata = {"source": "internal", "dev_task_token": str(uuid.uuid4())}
        result = reg.resolve_scope(fake_metadata["dev_task_token"])
        assert result is None

    def test_llm_generated_token_cannot_establish_authorization(self, registered_scope):
        """SEC-3 requirement 7: LLM-generated token cannot create authorization."""
        token, ws, reg, proj = registered_scope
        # LLM might generate a plausible UUID — it cannot be registered unless
        # trusted internal code registers it. Test that an arbitrary UUID fails.
        llm_generated = "12345678-1234-4321-abcd-123456789abc"
        result = reg.resolve_scope(llm_generated)
        assert result is None

    def test_external_caller_cannot_register_via_metadata(self, registered_scope):
        """SEC-3 requirement 8: external callers cannot register scopes."""
        # WorkScopeRegistry.register_scope() requires a WorkScope instance.
        # An external caller providing metadata cannot call register_scope()
        # through the normal AgentRequest path — it's not exposed.
        # This test verifies that passing arbitrary dicts doesn't work.
        token, ws, reg, proj = registered_scope
        with pytest.raises(TypeError):
            reg.register_scope("new-token", {"fake": "scope"})  # type: ignore


# ═══════════════════════════════════════════════════════════════════════════════
# SEC-4 — Immediate WorkScope revocation (LiveAuthHandle)
# ═══════════════════════════════════════════════════════════════════════════════

class TestLiveAuthHandle:
    """Tests for the LiveAuthHandle revocation guarantee."""

    def _make_handle(self, token, reg, proj, agent_id="default"):
        """Helper: issue a context and create a live handle."""
        enforcer = ScopeEnforcer(proj)
        ctx = reg.issue_task_context(token, agent_id=agent_id)
        return reg.create_live_handle(ctx, enforcer)

    def test_authorize_grants_read_in_project(self, registered_scope, tmp_path):
        """Live handle authorizes a permitted operation."""
        token, ws, reg, proj = registered_scope
        handle = self._make_handle(token, reg, proj)
        target = tmp_path / "file.txt"
        target.touch()
        resolved = handle.authorize(OperationType.FILE_READ, target, agent_id="default")
        assert resolved is not None

    def test_revocation_invalidates_at_next_boundary(self, registered_scope, tmp_path):
        """
        SEC-4: revoke → cached handle → authorize() must fail.

        Sequence:
        1. Register WorkScope.
        2. Create live handle (caches context).
        3. Revoke the scope.
        4. Call authorize() — must raise LiveAuthError.
        """
        token, ws, reg, proj = registered_scope
        handle = self._make_handle(token, reg, proj)
        # Step 3: revoke
        reg.revoke_scope(token)
        # Step 4: authorize must now fail
        target = tmp_path / "file.txt"
        target.touch()
        with pytest.raises(LiveAuthError, match="revoked|not available"):
            handle.authorize(OperationType.FILE_READ, target, agent_id="default")

    def test_agent_mismatch_raises_live_auth_error(self, registered_scope, tmp_path):
        """Different agent cannot use another task's handle."""
        token, ws, reg, proj = registered_scope
        # Context issued for 'agent-A'
        enforcer = ScopeEnforcer(proj)
        ctx = reg.issue_task_context(token, agent_id="agent-A")
        handle = reg.create_live_handle(ctx, enforcer)
        target = tmp_path / "file.txt"
        target.touch()
        # authorize() as 'agent-B' — must fail
        with pytest.raises(LiveAuthError, match="identity mismatch"):
            handle.authorize(OperationType.FILE_READ, target, agent_id="agent-B")

    def test_expired_context_raises_live_auth_error(self, registered_scope, tmp_path):
        """Expired context fails authorization."""
        token, ws, reg, proj = registered_scope
        enforcer = ScopeEnforcer(proj)
        ctx = reg.issue_task_context(token, agent_id="default", ttl_seconds=0.001)
        handle = reg.create_live_handle(ctx, enforcer)
        time.sleep(0.05)
        target = tmp_path / "file.txt"
        target.touch()
        with pytest.raises(LiveAuthError, match="expired"):
            handle.authorize(OperationType.FILE_READ, target, agent_id="default")

    def test_path_outside_project_rejected(self, registered_scope, tmp_path):
        """Path outside project root is rejected even with valid scope."""
        token, ws, reg, proj = registered_scope
        handle = self._make_handle(token, reg, proj)
        # tmp_path IS the project root; use a sibling directory
        outside = tmp_path.parent / "outside_project"
        outside.mkdir(exist_ok=True)
        target = outside / "file.txt"
        target.touch()
        with pytest.raises(LiveAuthError):
            handle.authorize(OperationType.FILE_READ, target, agent_id="default")

    def test_unpermitted_operation_rejected(self, tmp_path):
        """Operation not in WorkScope.permitted_operations is rejected."""
        proj = ProjectScope.create("test", tmp_path)
        reg = WorkScopeRegistry()
        token = reg.generate_token()
        # Only FILE_READ permitted — not FILE_DELETE
        ws = WorkScope.create(proj, "task-narrow", {OperationType.FILE_READ})
        reg.register_scope(token, ws)
        enforcer = ScopeEnforcer(proj)
        ctx = reg.issue_task_context(token, agent_id="default")
        handle = reg.create_live_handle(ctx, enforcer)
        target = tmp_path / "file.txt"
        target.touch()
        with pytest.raises(LiveAuthError):
            handle.authorize(OperationType.FILE_DELETE, target, agent_id="default")

    def test_revocation_during_concurrent_requests(self, tmp_path):
        """
        SEC-4 concurrent revocation test.

        Thread A holds a live handle and loops authorize() calls.
        Thread B revokes the scope mid-loop.
        After revocation, Thread A's subsequent authorize() calls must fail.
        """
        proj = ProjectScope.create("test", tmp_path)
        reg = WorkScopeRegistry()
        token = reg.generate_token()
        ws = WorkScope.create(proj, "task-concurrent", {OperationType.FILE_READ})
        reg.register_scope(token, ws)
        enforcer = ScopeEnforcer(proj)
        ctx = reg.issue_task_context(token, agent_id="default")
        handle = reg.create_live_handle(ctx, enforcer)

        target = tmp_path / "file.txt"
        target.touch()

        results: list = []
        revoke_done = threading.Event()

        def thread_a():
            # Run for up to 2 seconds, checking authorization each iteration
            deadline = time.time() + 2.0
            while time.time() < deadline:
                try:
                    handle.authorize(OperationType.FILE_READ, target, agent_id="default")
                    results.append("ok")
                except LiveAuthError:
                    results.append("denied")
                time.sleep(0.005)
                # Once revoked, run a few more iterations to confirm consistent denial
                if revoke_done.is_set() and len([r for r in results if r == "denied"]) >= 3:
                    break

        def thread_b():
            # Give thread A time to get some successful authorizations
            time.sleep(0.05)
            reg.revoke_scope(token)
            revoke_done.set()

        t_a = threading.Thread(target=thread_a)
        t_b = threading.Thread(target=thread_b)
        t_a.start()
        t_b.start()
        t_a.join(timeout=5)
        t_b.join(timeout=5)

        # At least one successful authorization must have occurred before revocation
        assert "ok" in results, f"Expected at least one ok before revocation: {results}"
        # After revocation, at least one denial must have been recorded
        assert "denied" in results, (
            f"Expected at least one denied after revocation, got: {results}"
        )
        # No "ok" should appear after the first "denied"
        first_denied = results.index("denied")
        post_deny = results[first_denied:]
        assert all(r == "denied" for r in post_deny), (
            f"Found 'ok' after revocation: {post_deny}"
        )

    def test_revoke_then_re_register_allows_new_handle(self, tmp_path):
        """Revoking and re-registering a new scope under a new token works."""
        proj = ProjectScope.create("test", tmp_path)
        reg = WorkScopeRegistry()
        token1 = reg.generate_token()
        ws1 = WorkScope.create(proj, "task-v1", {OperationType.FILE_READ})
        reg.register_scope(token1, ws1)
        reg.revoke_scope(token1)

        token2 = reg.generate_token()
        ws2 = WorkScope.create(proj, "task-v2", {OperationType.FILE_READ})
        reg.register_scope(token2, ws2)

        enforcer = ScopeEnforcer(proj)
        ctx2 = reg.issue_task_context(token2, agent_id="default")
        handle2 = reg.create_live_handle(ctx2, enforcer)
        target = tmp_path / "file.txt"
        target.touch()
        resolved = handle2.authorize(OperationType.FILE_READ, target, agent_id="default")
        assert resolved is not None


# ═══════════════════════════════════════════════════════════════════════════════
# SEC-5 — Canonical fingerprint serialization (dfp2)
# ═══════════════════════════════════════════════════════════════════════════════

class TestFingerprintDfp2:
    """Tests for the dfp2 JSON canonical fingerprint."""

    def _fp(self, **kwargs):
        defaults = dict(
            scope_id=str(uuid.uuid4()),
            agent_id="agent-X",
            task_id="task-123",
            op_type=OperationType.FILE_READ,
        )
        defaults.update(kwargs)
        return compute_dev_fingerprint(**defaults)

    def test_schema_version_is_dfp2(self):
        result = self._fp()
        assert result.schema_version == "dfp2"
        assert result.fingerprint.startswith("dfp2:")

    def test_identical_inputs_produce_identical_fingerprint(self):
        scope = str(uuid.uuid4())
        fp1 = self._fp(scope_id=scope)
        fp2 = self._fp(scope_id=scope)
        assert fp1.fingerprint == fp2.fingerprint

    def test_different_agents_produce_different_fingerprints(self):
        scope = str(uuid.uuid4())
        fp1 = self._fp(scope_id=scope, agent_id="agent-A")
        fp2 = self._fp(scope_id=scope, agent_id="agent-B")
        assert fp1.fingerprint != fp2.fingerprint

    def test_different_tasks_produce_different_fingerprints(self):
        scope = str(uuid.uuid4())
        fp1 = self._fp(scope_id=scope, task_id="task-1")
        fp2 = self._fp(scope_id=scope, task_id="task-2")
        assert fp1.fingerprint != fp2.fingerprint

    def test_different_scopes_produce_different_fingerprints(self):
        fp1 = self._fp(scope_id=str(uuid.uuid4()))
        fp2 = self._fp(scope_id=str(uuid.uuid4()))
        assert fp1.fingerprint != fp2.fingerprint

    def test_different_paths_produce_different_fingerprints(self, tmp_path):
        a = tmp_path / "file_a.txt"
        b = tmp_path / "file_b.txt"
        a.touch()
        b.touch()
        fp1 = self._fp(resolved_path=a)
        fp2 = self._fp(resolved_path=b)
        assert fp1.fingerprint != fp2.fingerprint

    def test_different_file_content_produces_different_fingerprints(self):
        scope = str(uuid.uuid4())
        fp1 = self._fp(scope_id=scope, content=b"content-A", op_type=OperationType.FILE_WRITE)
        fp2 = self._fp(scope_id=scope, content=b"content-B", op_type=OperationType.FILE_WRITE)
        assert fp1.fingerprint != fp2.fingerprint

    def test_different_policy_versions_produce_different_fingerprints(self):
        scope = str(uuid.uuid4())
        fp1 = self._fp(scope_id=scope, policy_version="ep1")
        fp2 = self._fp(scope_id=scope, policy_version="ep2")
        assert fp1.fingerprint != fp2.fingerprint

    def test_arguments_with_spaces_distinguished_from_multiple_args(self):
        """'a b' as one arg ≠ ['a', 'b'] as two args."""
        scope = str(uuid.uuid4())
        fp1 = self._fp(scope_id=scope, argv=["a b"])
        fp2 = self._fp(scope_id=scope, argv=["a", "b"])
        assert fp1.fingerprint != fp2.fingerprint

    def test_pipe_in_agent_id_does_not_cause_ambiguity(self):
        """
        SEC-5: pipe character in agent_id cannot create a fingerprint collision.
        In dfp2, fields are JSON values — '|' is just a string character.
        """
        scope = str(uuid.uuid4())
        # agent_id containing pipe
        fp1 = self._fp(scope_id=scope, agent_id="agent|A", task_id="task-1")
        # agent_id and task_id split at pipe boundary (the old dfp1 risk)
        fp2 = self._fp(scope_id=scope, agent_id="agent", task_id="A|task-1")
        # In dfp2 these must produce different fingerprints
        assert fp1.fingerprint != fp2.fingerprint

    def test_pipe_in_task_id_does_not_cause_ambiguity(self):
        """Pipe in task_id: dfp2 JSON prevents delimiter collision."""
        scope = str(uuid.uuid4())
        fp1 = self._fp(scope_id=scope, agent_id="a|b", task_id="c")
        fp2 = self._fp(scope_id=scope, agent_id="a", task_id="b|c")
        assert fp1.fingerprint != fp2.fingerprint

    def test_secret_token_not_in_fingerprint(self, registered_scope):
        """Secret task tokens must not appear in the fingerprint string."""
        token, ws, reg, proj = registered_scope
        fp = compute_dev_fingerprint(
            scope_id=ws.scope_id,
            agent_id=ws.agent_id,
            task_id=ws.task_id,
            op_type=OperationType.FILE_READ,
        )
        assert token not in fp.fingerprint
        assert token not in fp.display_summary

    def test_fingerprint_format_is_sha256_prefixed(self):
        result = self._fp()
        prefix, digest = result.fingerprint.split(":", 1)
        assert prefix == "dfp2"
        assert len(digest) == 64  # SHA-256 hex
        int(digest, 16)  # must be valid hex

    def test_project_id_in_fingerprint(self):
        """Different project_ids produce different fingerprints."""
        scope = str(uuid.uuid4())
        fp1 = self._fp(scope_id=scope, project_id="proj-A")
        fp2 = self._fp(scope_id=scope, project_id="proj-B")
        assert fp1.fingerprint != fp2.fingerprint


class TestFingerprintDfp1Legacy:
    """Tests for the retained dfp1 legacy fingerprint."""

    def _fp_legacy(self, **kwargs):
        defaults = dict(
            scope_id=str(uuid.uuid4()),
            agent_id="agent-X",
            task_id="task-123",
            op_type=OperationType.FILE_READ,
        )
        defaults.update(kwargs)
        return compute_dev_fingerprint_legacy(**defaults)

    def test_schema_version_is_dfp1(self):
        result = self._fp_legacy()
        assert result.schema_version == "dfp1"
        assert result.fingerprint.startswith("dfp1|")

    def test_dfp1_and_dfp2_produce_different_fingerprints(self):
        """dfp1 and dfp2 must never produce the same fingerprint string."""
        scope = str(uuid.uuid4())
        fp1 = self._fp_legacy(scope_id=scope, agent_id="agent-X", task_id="t")
        fp2 = compute_dev_fingerprint(
            scope_id=scope, agent_id="agent-X", task_id="t",
            op_type=OperationType.FILE_READ
        )
        assert fp1.fingerprint != fp2.fingerprint

    def test_dfp1_identical_inputs_produce_identical_fingerprint(self):
        scope = str(uuid.uuid4())
        fp1 = self._fp_legacy(scope_id=scope)
        fp2 = self._fp_legacy(scope_id=scope)
        assert fp1.fingerprint == fp2.fingerprint

    def test_dfp1_different_agents_produce_different_fingerprints(self):
        scope = str(uuid.uuid4())
        fp1 = self._fp_legacy(scope_id=scope, agent_id="a")
        fp2 = self._fp_legacy(scope_id=scope, agent_id="b")
        assert fp1.fingerprint != fp2.fingerprint


# ═══════════════════════════════════════════════════════════════════════════════
# SEC-10 — Windows ADS path validation (all path components)
# ═══════════════════════════════════════════════════════════════════════════════

class TestADSValidationAllComponents:
    """Tests that ADS detection covers all path components, not just filename."""

    @pytest.fixture()
    def enforcer_tmp(self, tmp_path):
        proj = ProjectScope.create("test", tmp_path)
        return ScopeEnforcer(proj), tmp_path

    def test_ads_in_filename_rejected(self, enforcer_tmp):
        """ADS in the filename component must be rejected (pre-existing check)."""
        enforcer, root = enforcer_tmp
        raw = str(root / "file.txt:stream")
        with pytest.raises(AuthorizationError, match="Alternate Data Stream"):
            enforcer.check_path(raw)

    def test_ads_in_intermediate_directory_rejected(self, enforcer_tmp):
        """
        SEC-10: ADS in an intermediate directory component must be rejected.

        'C:\\project\\dir:stream\\file.txt' — the 'dir:stream' component
        was NOT previously caught.
        """
        enforcer, root = enforcer_tmp
        raw = str(root / "dir:stream" / "file.txt")
        with pytest.raises(AuthorizationError, match="Alternate Data Stream"):
            enforcer.check_path(raw)

    def test_ads_in_multiple_components_rejected(self, enforcer_tmp):
        """ADS in multiple components: first one encountered must be rejected."""
        enforcer, root = enforcer_tmp
        raw = str(root / "dir:meta" / "sub:meta" / "file.txt")
        with pytest.raises(AuthorizationError, match="Alternate Data Stream"):
            enforcer.check_path(raw)

    def test_valid_drive_letter_path_accepted(self, tmp_path):
        """Drive letter 'C:' must NOT be rejected as ADS."""
        proj = ProjectScope.create("test", tmp_path)
        enforcer = ScopeEnforcer(proj)
        # Create a valid file inside the project
        f = tmp_path / "file.txt"
        f.touch()
        # Should not raise — the drive letter C: is not an ADS
        result = enforcer.check_path(str(f))
        assert result is not None

    def test_valid_path_with_no_colon_accepted(self, enforcer_tmp):
        """Normal path with no ADS must pass."""
        enforcer, root = enforcer_tmp
        subdir = root / "src" / "module"
        subdir.mkdir(parents=True, exist_ok=True)
        f = subdir / "code.py"
        f.touch()
        result = enforcer.check_path(str(f))
        assert result is not None

    def test_reserved_device_name_rejected(self, enforcer_tmp):
        """NUL, CON, COM1 etc. must still be rejected (existing protection)."""
        enforcer, root = enforcer_tmp
        for name in ["NUL", "CON", "COM1", "LPT1"]:
            raw = str(root / name)
            with pytest.raises(AuthorizationError):
                enforcer.check_path(raw)

    def test_device_namespace_path_rejected(self, enforcer_tmp):
        """\\\\.\\ device paths must still be rejected."""
        enforcer, root = enforcer_tmp
        with pytest.raises(AuthorizationError):
            enforcer.check_path("\\\\.\\PhysicalDrive0")

    def test_trailing_dots_rejected(self, enforcer_tmp):
        """Trailing dots on path component must still be rejected."""
        enforcer, root = enforcer_tmp
        raw = str(root / "file.txt.")
        with pytest.raises(AuthorizationError):
            enforcer.check_path(raw)

    def test_null_byte_rejected(self, enforcer_tmp):
        """Null bytes in path must still be rejected."""
        enforcer, root = enforcer_tmp
        raw = str(root / "file\x00.txt")
        with pytest.raises(AuthorizationError, match="null byte"):
            enforcer.check_path(raw)

    def test_path_traversal_rejected(self, enforcer_tmp):
        """Path traversal outside project root must be rejected."""
        enforcer, root = enforcer_tmp
        raw = str(root / ".." / ".." / "etc" / "passwd")
        with pytest.raises(AuthorizationError, match="outside"):
            enforcer.check_path(raw)


# ═══════════════════════════════════════════════════════════════════════════════
# AUDIT — AuditLog multi-instance safety
# ═══════════════════════════════════════════════════════════════════════════════

class TestAuditLogMultiInstanceSafety:
    """Tests for get_shared_audit_log() and shared-writer guarantees."""

    def _make_record(self, event_type=AuditEventType.AUTH_GRANTED):
        return AuditRecord(event_type=event_type, outcome="test")

    def test_same_path_returns_same_instance(self, tmp_path):
        """Multiple calls for the same canonical path return the same object."""
        log_path = tmp_path / "audit.jsonl"
        log_a = get_shared_audit_log(log_path)
        log_b = get_shared_audit_log(log_path)
        assert log_a is log_b

    def test_different_paths_return_different_instances(self, tmp_path):
        log_a = get_shared_audit_log(tmp_path / "log_a.jsonl")
        log_b = get_shared_audit_log(tmp_path / "log_b.jsonl")
        assert log_a is not log_b

    def test_case_normalized_paths_same_instance(self, tmp_path):
        """On Windows, paths differing only in case map to the same instance."""
        log_path = tmp_path / "Audit.jsonl"
        log_a = get_shared_audit_log(str(log_path).upper())
        log_b = get_shared_audit_log(str(log_path).lower())
        assert log_a is log_b

    def test_concurrent_appends_produce_valid_chain(self, tmp_path):
        """
        Multiple threads appending to the shared log must not corrupt the chain.
        """
        log = get_shared_audit_log(tmp_path / "concurrent.jsonl")
        n_records = 40
        barrier = threading.Barrier(4)

        def writer():
            barrier.wait()
            for _ in range(n_records // 4):
                log.append(self._make_record())

        threads = [threading.Thread(target=writer) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        records = log.read_all()
        assert len(records) == n_records

        is_valid, errors = log.verify_chain()
        assert is_valid, f"Chain errors: {errors}"

    def test_multiple_constructions_do_not_produce_conflicting_chain_heads(
        self, tmp_path
    ):
        """
        Getting the same log twice and writing from each reference must
        not produce a split chain.
        """
        log_path = tmp_path / "shared.jsonl"
        ref1 = get_shared_audit_log(log_path)
        ref2 = get_shared_audit_log(log_path)
        assert ref1 is ref2  # same instance — guaranteed no split chain

        ref1.append(self._make_record(AuditEventType.AUTH_GRANTED))
        ref2.append(self._make_record(AuditEventType.AUTH_DENIED))
        ref1.append(self._make_record(AuditEventType.SCOPE_REGISTERED))

        is_valid, errors = ref1.verify_chain()
        assert is_valid, f"Chain errors after shared writes: {errors}"

    def test_malformed_record_handled_safely(self, tmp_path):
        """Malformed JSONL lines are skipped, not raised."""
        log_path = tmp_path / "malformed.jsonl"
        log = get_shared_audit_log(log_path)
        log.append(self._make_record())

        # Inject a malformed line directly
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("{this is not valid json}\n")

        log2 = get_shared_audit_log(log_path)
        records = log2.read_all()  # must not raise
        # At least the first good record is returned
        assert len(records) >= 1

    def test_secrets_remain_redacted(self, tmp_path):
        """Secret values must not appear in the written log."""
        log = get_shared_audit_log(tmp_path / "secrets.jsonl")
        secret = "super-secret-token-" + str(uuid.uuid4())
        rec = AuditRecord(
            event_type=AuditEventType.AUTH_GRANTED,
            outcome="ok",
            extra={"token": secret},
        )
        log.append(rec)
        content = log_path_text = (tmp_path / "secrets.jsonl").read_text(encoding="utf-8")
        assert secret not in content
        assert "<REDACTED>" in content

    def test_existing_log_records_readable(self, tmp_path):
        """Pre-existing records written by a previous AuditLog are readable."""
        log_path = tmp_path / "existing.jsonl"
        # Write with a direct AuditLog instance (simulates existing records)
        direct = AuditLog(log_path)
        direct.append(self._make_record(AuditEventType.SCOPE_REGISTERED))
        direct.append(self._make_record(AuditEventType.SCOPE_RESOLVED))

        # Now read via shared log
        shared = get_shared_audit_log(log_path)
        records = shared.read_all()
        assert len(records) >= 2
        event_types = {r.event_type for r in records}
        assert AuditEventType.SCOPE_REGISTERED in event_types
        assert AuditEventType.SCOPE_RESOLVED in event_types

    def test_chain_verifies_after_mixed_reads_and_writes(self, tmp_path):
        """Read operations must not interfere with chain integrity."""
        log = get_shared_audit_log(tmp_path / "mixed.jsonl")
        for i in range(5):
            log.append(self._make_record())
            _ = log.read_all()  # interleaved reads
        for i in range(5):
            log.append(self._make_record())

        is_valid, errors = log.verify_chain()
        assert is_valid, f"Chain errors: {errors}"


# ═══════════════════════════════════════════════════════════════════════════════
# Backward Compatibility
# ═══════════════════════════════════════════════════════════════════════════════

class TestBackwardCompatibility:
    """Verify DEV-1 interfaces remain intact."""

    def test_skillcontext_without_work_scope(self):
        """Existing SkillContext without work_scope still constructs."""
        from core.skills.base import SkillContext
        from unittest.mock import MagicMock
        ctx = SkillContext(runtime=MagicMock())
        assert ctx.work_scope is None

    def test_skillcontext_with_work_scope(self, registered_scope):
        """SkillContext with work_scope still constructs."""
        from core.skills.base import SkillContext
        from unittest.mock import MagicMock
        token, ws, reg, proj = registered_scope
        ctx = SkillContext(runtime=MagicMock(), work_scope=ws)
        assert ctx.work_scope is ws

    def test_dev1_fingerprint_still_importable(self):
        """compute_dev_fingerprint is still importable and callable."""
        result = compute_dev_fingerprint(
            scope_id=str(uuid.uuid4()),
            agent_id="agent",
            task_id="task",
            op_type=OperationType.CODE_READ,
        )
        assert result.fingerprint.startswith("dfp2:")

    def test_legacy_fingerprint_importable(self):
        """compute_dev_fingerprint_legacy is importable and callable."""
        result = compute_dev_fingerprint_legacy(
            scope_id=str(uuid.uuid4()),
            agent_id="agent",
            task_id="task",
            op_type=OperationType.CODE_READ,
        )
        assert result.fingerprint.startswith("dfp1|")

    def test_work_scope_registry_resolve_scope_still_works(self, registered_scope):
        """resolve_scope() backward compatibility."""
        token, ws, reg, proj = registered_scope
        result = reg.resolve_scope(token)
        assert result is ws

    def test_scope_enforcer_check_path_still_works(self, tmp_path):
        """check_path() backward compatibility."""
        proj = ProjectScope.create("test", tmp_path)
        enforcer = ScopeEnforcer(proj)
        f = tmp_path / "file.txt"
        f.touch()
        resolved = enforcer.check_path(str(f))
        assert resolved == f.resolve()

    def test_audit_log_direct_construction_still_works(self, tmp_path):
        """Direct AuditLog() construction still works for backward compat."""
        log = AuditLog(tmp_path / "direct.jsonl")
        log.append(AuditRecord(event_type=AuditEventType.AUTH_GRANTED, outcome="ok"))
        records = log.read_all()
        assert len(records) == 1

    def test_destructive_intents_include_coding(self):
        """AgentController still has coding.* in _DESTRUCTIVE_INTENTS."""
        from core.agent_controller import _DESTRUCTIVE_INTENTS
        assert "coding.run_command" in _DESTRUCTIVE_INTENTS
        assert "coding.git_add" in _DESTRUCTIVE_INTENTS
        assert "coding.git_commit" in _DESTRUCTIVE_INTENTS
        assert "coding.git_branch" in _DESTRUCTIVE_INTENTS

    def test_permission_engine_coding_at_high_trust(self):
        """PermissionEngine still requires 'high' trust for 'coding' namespace."""
        from core.permission_engine import PermissionEngine, PERMISSION_MAP
        # Verify the PERMISSION_MAP directly — 'coding' at 'high' only
        assert "coding" in PERMISSION_MAP["high"]
        assert "coding" not in PERMISSION_MAP.get("medium", set())
        assert "coding" not in PERMISSION_MAP.get("low", set())

    def test_coding_capabilities_registered(self):
        """All 6 coding.* capabilities still registered in production."""
        from core.production.permissions import CAPABILITY_REGISTRY
        for cap in [
            "coding.read", "coding.write", "coding.run_command",
            "coding.git_add", "coding.git_commit", "coding.git_branch",
        ]:
            assert cap in CAPABILITY_REGISTRY, f"Missing capability: {cap}"
