"""
core.development.work_scope — Per-task permission envelope.

A WorkScope defines what a single development task is authorised to do
within a ProjectScope.  It is always narrower than or equal to its parent
ProjectScope.

Security notes
--------------
- WorkScope objects are created by trusted internal code
  (:class:`~core.development.work_scope_registry.WorkScopeRegistry`).
- They must NEVER be constructed from ``AgentRequest.metadata`` directly.
- A missing, invalid, expired, or revoked WorkScope always fails closed.
- No global mutable active WorkScope is maintained.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import FrozenSet, Optional, Set

from core.development.project_scope import ProjectScope
from core.development.execution_policy import OperationType


class WorkScopeState(Enum):
    """Lifecycle state of a WorkScope."""

    ACTIVE  = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


@dataclass(frozen=True)
class WorkScope:
    """
    Per-task permission envelope.

    A WorkScope is always subordinate to a :class:`~core.development
    .project_scope.ProjectScope`.  It narrows the set of permitted
    operations and paths for a single development task.

    Attributes
    ----------
    scope_id : str
        Unique identifier for this WorkScope (UUID4).
    project_scope : ProjectScope
        The parent project boundary.  WorkScope cannot exceed this.
    task_id : str
        Development task identifier (issued by DevelopmentTaskStore).
    agent_id : str
        Agent identifier.  ``"default"`` for the main NEMO agent.
    permitted_operations : frozenset of OperationType
        Explicit set of allowed operation types.
    permitted_path_patterns : frozenset of str
        Glob patterns (relative to project root) further restricting
        permitted paths.  Empty frozenset means the entire project root is
        allowed (still bounded by ProjectScope.root).
    issued_at : float
        Unix timestamp when this WorkScope was created.
    expires_at : float
        Unix timestamp after which this scope is considered expired.
    state : WorkScopeState
        Current lifecycle state.
    """

    scope_id:                str
    project_scope:           ProjectScope
    task_id:                 str
    agent_id:                str                       = "default"
    permitted_operations:    FrozenSet[OperationType]  = field(default_factory=frozenset)
    permitted_path_patterns: FrozenSet[str]            = field(default_factory=frozenset)
    issued_at:               float                     = field(default_factory=time.time)
    expires_at:              float                     = field(
        default_factory=lambda: time.time() + 3600.0
    )
    state:                   WorkScopeState            = WorkScopeState.ACTIVE

    def __post_init__(self) -> None:
        if not self.scope_id:
            raise ValueError("WorkScope.scope_id must be non-empty.")
        if not isinstance(self.project_scope, ProjectScope):
            raise TypeError(
                "WorkScope.project_scope must be a ProjectScope instance."
            )
        if not self.task_id or not str(self.task_id).strip():
            raise ValueError("WorkScope.task_id must be non-empty.")
        if self.expires_at <= self.issued_at:
            raise ValueError("WorkScope.expires_at must be after issued_at.")
        # Coerce mutable sets to frozensets (defensive)
        if not isinstance(self.permitted_operations, frozenset):
            object.__setattr__(
                self, "permitted_operations", frozenset(self.permitted_operations)
            )
        if not isinstance(self.permitted_path_patterns, frozenset):
            object.__setattr__(
                self,
                "permitted_path_patterns",
                frozenset(self.permitted_path_patterns),
            )

    # ── State helpers -----------------------------------------------------

    @property
    def is_active(self) -> bool:
        """``True`` if the scope is ACTIVE and has not expired by time."""
        return (
            self.state == WorkScopeState.ACTIVE
            and time.time() < self.expires_at
        )

    @property
    def is_expired(self) -> bool:
        """``True`` if the TTL has elapsed or state is EXPIRED."""
        return (
            self.state == WorkScopeState.EXPIRED or time.time() >= self.expires_at
        )

    @property
    def is_revoked(self) -> bool:
        """``True`` if the scope has been explicitly revoked."""
        return self.state == WorkScopeState.REVOKED

    # ── Permission helpers ------------------------------------------------

    def allows_operation(self, op: OperationType) -> bool:
        """Return ``True`` if *op* is in the permitted operations set."""
        if not self.is_active:
            return False
        return op in self.permitted_operations

    def allows_path(self, resolved_path: Path) -> bool:
        """
        Return ``True`` if *resolved_path* is within the permitted boundary.

        *resolved_path* must already be resolved by the caller
        (via :meth:`~core.development.scope_enforcer.ScopeEnforcer.check_path`).
        """
        if not self.is_active:
            return False
        if not self.project_scope.contains(resolved_path):
            return False
        if not self.permitted_path_patterns:
            # Empty set → entire project root is allowed
            return True
        # Match against glob patterns rooted at project root
        try:
            rel = resolved_path.relative_to(self.project_scope.root)
        except ValueError:
            return False
        for pattern in self.permitted_path_patterns:
            if rel.match(pattern):
                return True
        return False

    # ── Factory -----------------------------------------------------------

    @classmethod
    def create(
        cls,
        project_scope: ProjectScope,
        task_id: str,
        permitted_operations: "Set[OperationType] | FrozenSet[OperationType]",
        agent_id: str = "default",
        ttl_seconds: float = 3600.0,
        permitted_path_patterns: Optional["Set[str]"] = None,
    ) -> "WorkScope":
        """
        Create a WorkScope under *project_scope*.

        Called **only** by trusted internal code
        (:class:`~core.development.work_scope_registry.WorkScopeRegistry`).
        """
        now = time.time()
        return cls(
            scope_id=str(uuid.uuid4()),
            project_scope=project_scope,
            task_id=task_id,
            agent_id=agent_id,
            permitted_operations=frozenset(permitted_operations),
            permitted_path_patterns=frozenset(permitted_path_patterns or set()),
            issued_at=now,
            expires_at=now + ttl_seconds,
            state=WorkScopeState.ACTIVE,
        )

    def __repr__(self) -> str:  # pragma: no cover
        ops = sorted(op.value for op in self.permitted_operations)
        return (
            f"WorkScope(scope_id={self.scope_id[:8]}, task_id={self.task_id!r}, "
            f"agent_id={self.agent_id!r}, ops={ops}, state={self.state.value})"
        )
