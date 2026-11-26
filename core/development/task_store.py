"""
core.development.task_store — DevelopmentTaskStore: production ownership boundary.

DevelopmentTaskStore is the SOLE intended production caller for WorkScope
registration and DevTaskContext issuance.  It owns a WorkScopeRegistry and
mediates all interactions with it.

Design constraints (PRE-4)
--------------------------
- No external code should call WorkScopeRegistry.register_scope() directly
  in production. DevelopmentTaskStore is the gating layer.
- Prevents unintended production code from bypassing the ownership boundary.
- Provides a stable API that hides registry internals.
- Owns the ScopeEnforcer used for path validation.
"""
from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from core.development.work_scope import WorkScope
from core.development.work_scope_registry import WorkScopeRegistry
from core.development.project_scope import ProjectScope
from core.development.scope_enforcer import ScopeEnforcer
from core.development.execution_policy import OperationType, DEV1_PERMITTED_OPS
from core.development.audit_record import AuditLog, AuditWriteError
from core.development.dev_task_context import DevTaskContext

_log = logging.getLogger("orbit.development.task_store")


class DevelopmentTaskStore:
    """
    Production ownership boundary for development task scope management.

    Wraps a :class:`WorkScopeRegistry` and is the sole intended production
    caller for scope registration and context issuance.

    Parameters
    ----------
    registry : WorkScopeRegistry
        The underlying registry.  Created externally (by ORBITRuntime) and
        injected so that the same audit-wired instance can be shared with
        AgentController.
    project_scope : ProjectScope, optional
        Default project scope used when creating WorkScopes.  Can be
        overridden per-task.
    agent_id : str
        Default agent identifier for issued contexts.
    """

    def __init__(
        self,
        registry: WorkScopeRegistry,
        project_scope: Optional[ProjectScope] = None,
        agent_id: str = "default",
    ) -> None:
        if not isinstance(registry, WorkScopeRegistry):
            raise TypeError(
                f"registry must be a WorkScopeRegistry, got "
                f"{type(registry).__name__}"
            )
        self._registry: WorkScopeRegistry = registry
        self._project_scope: Optional[ProjectScope] = project_scope
        self._agent_id: str = agent_id
        _log.info("[DEV-STORE] DevelopmentTaskStore initialised.")

    # ── Public API ─────────────────────────────────────────────────────────────

    def create_task(
        self,
        task_id: str,
        project_scope: Optional[ProjectScope] = None,
        permitted_operations: Optional[frozenset] = None,
        permitted_path_patterns: Optional[frozenset] = None,
        ttl_seconds: float = 3600.0,
        agent_id: Optional[str] = None,
    ) -> str:
        """
        Create a new development task and return its token.

        Generates a WorkScope, registers it under a fresh UUID4 token, and
        returns the token.  The token is the caller's only handle to the task.

        Parameters
        ----------
        task_id : str
            Unique identifier for the development task.
        project_scope : ProjectScope, optional
            Overrides the store-level default.  Required if no default was set.
        permitted_operations : frozenset of OperationType, optional
            Defaults to DEV1_PERMITTED_OPS.
        permitted_path_patterns : frozenset of str, optional
            Defaults to empty (entire project root).
        ttl_seconds : float
            Lifetime of the scope token.
        agent_id : str, optional
            Overrides the store-level default.

        Returns
        -------
        str
            UUID4 token to be passed to issue_context().

        Raises
        ------
        ValueError
            If task_id is empty or no project_scope is available.
        AuditWriteError
            If the registry requires audit and the write fails.
        """
        if not task_id or not str(task_id).strip():
            raise ValueError("task_id must be a non-empty string.")

        ps = project_scope or self._project_scope
        if ps is None:
            raise ValueError(
                "A project_scope is required (none provided and no store default)."
            )

        ops = permitted_operations if permitted_operations is not None else DEV1_PERMITTED_OPS
        patterns = permitted_path_patterns if permitted_path_patterns is not None else frozenset()
        aid = agent_id or self._agent_id

        now = time.time()
        scope = WorkScope(
            scope_id=str(uuid.uuid4()),
            project_scope=ps,
            task_id=task_id,
            agent_id=aid,
            permitted_operations=frozenset(ops),
            permitted_path_patterns=frozenset(patterns),
            issued_at=now,
            expires_at=now + ttl_seconds,
        )

        token = WorkScopeRegistry.generate_token()
        # Delegate to registry — rollback and audit enforcement happen there.
        self._registry.register_scope(token, scope, ttl_seconds=ttl_seconds)
        _log.info(
            "[DEV-STORE] Created task %r scope %s token_prefix=%s",
            task_id, scope.scope_id[:8], token[:8],
        )
        return token

    def issue_context(
        self,
        token: str,
        agent_id: Optional[str] = None,
        request_id: str = "",
        ttl_seconds: float = 3600.0,
    ) -> DevTaskContext:
        """
        Issue a DevTaskContext for a registered task token.

        SEC-3 closure: identity is taken from the registry, never from
        caller-supplied metadata.

        Parameters
        ----------
        token : str
            A token previously returned by :meth:`create_task`.
        agent_id : str, optional
            Overrides the store-level default.
        request_id : str
            If non-empty, binds the context to a specific AgentRequest.
        ttl_seconds : float
            Context lifetime.

        Returns
        -------
        DevTaskContext

        Raises
        ------
        ValueError
            If the token is unknown, expired, or its scope is not active.
        """
        aid = agent_id or self._agent_id
        return self._registry.issue_task_context(
            token=token,
            agent_id=aid,
            ttl_seconds=ttl_seconds,
            request_id=request_id,
        )

    def create_live_handle(
        self,
        context: DevTaskContext,
        enforcer: "Any",
    ) -> "Any":
        """
        Create a LiveAuthHandle wrapping *context* and the underlying registry.

        SEC-4 closure: every authorize() call re-resolves the scope so that
        revocation is effective at the next authorization boundary.
        """
        return self._registry.create_live_handle(context=context, enforcer=enforcer)

    def revoke_task(self, token: str) -> bool:
        """Revoke a task scope immediately.  Returns True if found."""
        return self._registry.revoke_scope(token)

    def resolve_scope(self, token: Optional[str]) -> Optional[WorkScope]:
        """Resolve a WorkScope from token (read-only, fail-closed)."""
        return self._registry.resolve_scope(token)

    @property
    def registry(self) -> WorkScopeRegistry:
        """Direct registry access for AgentController wiring only."""
        return self._registry
