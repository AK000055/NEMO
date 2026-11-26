"""
core.development.dev_task_context — Trusted internal development task context.

SEC-3 closure (DEV-1.2): Replace token-only authorization with a trusted
internal context object that binds project, task, agent, request and scope
identities at issuance time.

Trust model
-----------
A :class:`DevTaskContext` is issued exclusively by
:meth:`WorkScopeRegistry.issue_task_context`, which is the single trusted
issuance point inside NEMO.  The context is never derived from:

  - ``AgentRequest.metadata``
  - ``AgentRequest.source``
  - LLM-generated identifiers
  - Plugin-supplied claims
  - Caller-provided agent identity strings

The ``agent_id`` stored in this context is set by the registry at issuance
time from NEMO's internal agent descriptor — not from any external input.

Python object-reference trust
------------------------------
This context uses standard Python object identity for in-process trust.
A caller that obtains a ``DevTaskContext`` must already hold a reference
to a ``WorkScopeRegistry`` instance (available only to trusted internal code)
or must have received the context through the ``AgentController`` dispatch
path.

This is **NOT** protection against hostile code already executing inside the
same Python process.  Threat actors with arbitrary code execution in the NEMO
process can bypass this boundary.  This is explicitly documented and accepted
for the DEV-1 through DEV-4 threat model (cooperative, non-hostile runtime).

Agent identity binding
-----------------------
The ``intended_agent_id`` is set at issuance time.  :meth:`is_valid_for` checks
it on every authorization boundary.  An operator cannot supply an
``intended_agent_id`` through ``AgentRequest.metadata`` — only
:meth:`WorkScopeRegistry.issue_task_context` sets it.

Authorization boundary
-----------------------
A ``DevTaskContext`` by itself does NOT authorize an operation.  It is a
presentation credential.  Actual authorization is performed by
:class:`~core.development.live_auth_handle.LiveAuthHandle` which calls
``registry.resolve_scope()`` fresh at every operation boundary.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from core.development.work_scope_registry import WorkScopeRegistry
    from core.development.work_scope import WorkScope


@dataclass(frozen=True)
class DevTaskContext:
    """
    Trusted internal development task context.

    Issued exclusively by :meth:`WorkScopeRegistry.issue_task_context`.
    Binds a task token to its intended project, task, agent and request
    identity.  Used as the presentation credential passed through the
    AgentController dispatch path.

    Attributes
    ----------
    context_id : str
        Unique UUID4 for this context issuance (not the same as the token).
    task_token : str
        The registry lookup key (UUID4).  Used internally to call
        ``registry.resolve_scope(task_token)``.  Never logged in full.
    intended_agent_id : str
        Agent identifier set at issuance time by trusted internal code.
        May not match ``AgentRequest.source`` or metadata.
    task_id : str
        Development task identifier.
    project_id : str
        ``ProjectScope.scope_id`` at issuance time.
    issued_at : float
        Unix timestamp when this context was issued.
    expires_at : float
        Unix timestamp after which this context is invalid.
    request_id : str
        ``AgentRequest.request_id`` that triggered issuance.
        Empty string means "valid for any request" (used in long-running
        task contexts).
    """

    context_id:        str
    task_token:        str
    intended_agent_id: str
    task_id:           str
    project_id:        str
    issued_at:         float
    expires_at:        float
    request_id:        str = ""

    def __post_init__(self) -> None:
        if not self.context_id:
            raise ValueError("DevTaskContext.context_id must be non-empty.")
        if not self.task_token:
            raise ValueError("DevTaskContext.task_token must be non-empty.")
        if not self.intended_agent_id:
            raise ValueError("DevTaskContext.intended_agent_id must be non-empty.")
        if not self.task_id:
            raise ValueError("DevTaskContext.task_id must be non-empty.")
        if not self.project_id:
            raise ValueError("DevTaskContext.project_id must be non-empty.")
        if self.expires_at <= self.issued_at:
            raise ValueError("DevTaskContext.expires_at must be after issued_at.")

    @property
    def is_expired(self) -> bool:
        """``True`` if this context's lifetime has elapsed."""
        return time.time() >= self.expires_at

    def is_valid_for(
        self,
        agent_id: str,
        task_id: Optional[str] = None,
        project_id: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> bool:
        """
        Return ``True`` if this context is valid for the given identities.

        All supplied identities must match.  Expired contexts always return
        ``False``.

        Parameters
        ----------
        agent_id : str
            The agent making the request.  Must match ``intended_agent_id``.
        task_id : str, optional
            If supplied, must match this context's ``task_id``.
        project_id : str, optional
            If supplied, must match this context's ``project_id``.
        request_id : str, optional
            If supplied and this context has a non-empty ``request_id``,
            must match.  If ``request_id`` is empty on this context, any
            request is accepted.
        """
        if self.is_expired:
            return False
        if agent_id != self.intended_agent_id:
            return False
        if task_id is not None and task_id != self.task_id:
            return False
        if project_id is not None and project_id != self.project_id:
            return False
        if (
            request_id is not None
            and self.request_id  # context has a bound request_id
            and request_id != self.request_id
        ):
            return False
        return True

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"DevTaskContext(context_id={self.context_id[:8]}, "
            f"task_id={self.task_id!r}, agent_id={self.intended_agent_id!r}, "
            f"expired={self.is_expired})"
        )
