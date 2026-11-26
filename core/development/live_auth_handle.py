"""
core.development.live_auth_handle — Registry-backed live authorization handle.

SEC-4 closure (DEV-1.2): Replace cached-WorkScope authorization with a live
registry-backed handle that re-validates on every security-sensitive operation
boundary.

Design
------
A :class:`LiveAuthHandle` wraps a :class:`DevTaskContext` and a
:class:`~core.development.work_scope_registry.WorkScopeRegistry` reference.
At every authorization boundary, it calls
``registry.resolve_scope(task_token)`` fresh, which:

  1. Checks whether the token is still registered (not revoked).
  2. Checks whether the registry entry has expired.
  3. Returns ``None`` immediately after revocation.

This eliminates the DEV-1.1 SEC-4 finding: a revoked scope can no longer be
used even if the caller holds a previously resolved ``WorkScope`` reference,
because authorization is never granted from the cached object alone.

Revocation guarantee
--------------------
The guarantee is: **at the moment ``authorize()`` is called**, the registry
does not contain a live entry for the token.

If a revocation happens *during* the authorization check (between the
``resolve_scope()`` call and the ``ScopeEnforcer`` check), the already-fetched
WorkScope is used to authorize that one operation.  Instantaneous cancellation
of an already-in-progress operation is NOT guaranteed.  Any operation that has
passed its final ``authorize()`` call runs to completion.

This is the standard authorization guarantee: pre-operation check, not
mid-operation interruption.

Security notes
--------------
- A ``LiveAuthHandle`` is passed through the NEMO dispatch path, not through
  ``AgentRequest.metadata``.
- The registry reference is provided at construction time by trusted code.
- Python object-reference encapsulation is the enforcement mechanism.
  Hostile code with arbitrary process access can bypass this.  This is a
  documented limitation for the DEV-1 through DEV-4 threat model.
- Do not expose ``LiveAuthHandle`` in ``SkillContext.work_scope`` directly.
  Development skills must call ``live_handle.authorize()`` at each boundary.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, TYPE_CHECKING

from core.development.dev_task_context import DevTaskContext
from core.development.execution_policy import OperationType
from core.development.scope_enforcer import ScopeEnforcer, AuthorizationError

if TYPE_CHECKING:
    from core.development.work_scope_registry import WorkScopeRegistry
    from core.development.work_scope import WorkScope

_log = logging.getLogger("orbit.development.live_auth")


class LiveAuthError(AuthorizationError):
    """Raised when a live authorization check fails."""


@dataclass
class LiveAuthHandle:
    """
    Live authorization handle for a development operation boundary.

    Obtained via :meth:`WorkScopeRegistry.create_live_handle`.  Every
    security-sensitive development operation must call :meth:`authorize`
    immediately before performing the operation.

    Attributes
    ----------
    context : DevTaskContext
        The trusted task context.  Binds agent, task, project and request.
    enforcer : ScopeEnforcer
        The project-scope enforcer for path validation.
    registry : WorkScopeRegistry
        Live reference to the registry.  Used for fresh scope resolution.
    """

    context:  DevTaskContext
    enforcer: ScopeEnforcer
    registry: "WorkScopeRegistry"

    def authorize(
        self,
        op: OperationType,
        path: "Optional[str | Path]" = None,
        *,
        agent_id: str = "default",
    ) -> "Optional[Path]":
        """
        Authorize *op* on *path* at this operation boundary.

        Performs, in order:
        1. Context expiry check.
        2. Agent identity binding check.
        3. Live registry resolution (fresh call — revocation is reflected here).
        4. ``ScopeEnforcer.check_operation()`` (path traversal, ADS, reserved
           names, project-root boundary, WorkScope operation and path checks).

        Parameters
        ----------
        op : OperationType
            The operation being requested.
        path : str or Path, optional
            The target path.  Required for file/directory operations.
        agent_id : str
            The agent making this request.  Must match the context's
            ``intended_agent_id``.

        Returns
        -------
        Path or None
            The resolved canonical path if *path* was provided; ``None``
            otherwise.

        Raises
        ------
        LiveAuthError
            If context is expired, agent identity mismatches, the registry
            token is revoked/expired, or the path/operation is not permitted.
        """
        # 1. Context expiry
        if self.context.is_expired:
            raise LiveAuthError(
                f"DevTaskContext {self.context.context_id[:8]} has expired."
            )

        # 2. Agent identity binding
        if agent_id != self.context.intended_agent_id:
            raise LiveAuthError(
                f"Agent identity mismatch: expected "
                f"{self.context.intended_agent_id!r}, got {agent_id!r}. "
                f"Context {self.context.context_id[:8]} denied."
            )

        # 3. LIVE registry resolution — this is where revocation is enforced
        live_scope: Optional["WorkScope"] = self.registry.resolve_scope(
            self.context.task_token
        )
        if live_scope is None:
            raise LiveAuthError(
                f"WorkScope for task {self.context.task_id!r} is not available "
                f"(revoked, expired, or never registered). "
                f"Context {self.context.context_id[:8]} denied."
            )

        # 4. Task and project identity cross-check
        if live_scope.task_id != self.context.task_id:
            raise LiveAuthError(
                f"Task identity mismatch: context.task_id={self.context.task_id!r} "
                f"does not match live scope task_id={live_scope.task_id!r}."
            )
        if live_scope.project_scope.scope_id != self.context.project_id:
            raise LiveAuthError(
                f"Project identity mismatch: context.project_id="
                f"{self.context.project_id!r} does not match live scope "
                f"project_id={live_scope.project_scope.scope_id!r}."
            )

        # 5. ScopeEnforcer — path traversal, ADS, reserved names,
        #    project-root boundary, WorkScope operation and path permissions
        try:
            resolved = self.enforcer.check_operation(op, path, live_scope)
        except AuthorizationError as exc:
            raise LiveAuthError(str(exc)) from exc

        _log.debug(
            "[LIVE-AUTH] GRANTED op=%s path=%s task=%r agent=%r ctx=%s",
            op.value,
            resolved or "(none)",
            self.context.task_id,
            agent_id,
            self.context.context_id[:8],
        )
        return resolved
