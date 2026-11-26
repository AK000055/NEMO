"""
core.development.work_scope_registry — Trusted in-process WorkScope registry.

The WorkScopeRegistry is the sole authority for WorkScope issuance and
resolution.  It enforces the trust boundary described in DEV-0.3:

    ``AgentRequest.metadata["dev_task_token"]`` is used as a LOOKUP KEY
    **only**.  The WorkScope returned comes from this registry — never from
    metadata.

    A forged or unknown token returns ``None``.  An expired or revoked token
    returns ``None``.  The registry fails closed in every error path.

Token generation
----------------
Tokens are generated internally as UUID4 strings (122 bits of entropy).
They are NEVER derived from user text, LLM output, or external API input.
They are NEVER logged in full, included in LLM prompts, or exposed in
audit records (only the first 8 characters appear in logs for correlation).

Thread safety
-------------
A single :class:`threading.Lock` serialises all mutations (register, revoke,
GC) and resolution lookups, ensuring consistent expiry checks under
concurrent access.

DEV-1.4 hardening
-----------------
- Registry insertion is protected by a try/finally that rolls back on
  BaseException (including KeyboardInterrupt and SystemExit).
- Duplicate token detection is performed under the lock before insertion.
- UUID4 format validation is applied to every token before use.
- require_audit=True makes audit failures raise AuditWriteError instead of
  silently logging. The exception propagates to the caller after rollback.
- Audit note: a completed audit.append() that precedes an interrupted
  rollback may leave an audit record for a scope that was never finalised.
  This is a documented residual (R-AU-4): partial disk writes and
  cross-process crash atomicity are not guaranteed.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple

from core.development.project_scope import ProjectScope
from core.development.work_scope import WorkScope, WorkScopeState
from core.development.execution_policy import OperationType
from core.development.audit_record import (
    AuditLog, AuditRecord, AuditEventType, AuditWriteError,
)
from core.development.dev_task_context import DevTaskContext

_log = logging.getLogger("orbit.development.registry")

# UUID4 canonical form: 8-4-4-4-12 hex digits
_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _is_valid_token(token: object) -> bool:
    """Return True iff *token* is a non-empty string matching UUID4 format."""
    return isinstance(token, str) and bool(_UUID4_RE.match(token))


class WorkScopeRegistry:
    """
    Trusted in-process registry for :class:`~core.development.work_scope
    .WorkScope` instances.

    Only trusted internal code (``DevelopmentTaskStore``) should call
    :meth:`register_scope`.  ``AgentRequest.metadata`` must never be
    used to inject a WorkScope object directly.

    Parameters
    ----------
    audit_log : AuditLog, optional
        If provided, all registration, resolution, expiry and revocation
        events are appended to this log.
    require_audit : bool
        When True, audit failures during registration raise
        :class:`~core.development.audit_record.AuditWriteError` and the
        scope registration is rolled back.  When False (default) audit
        failures are logged and silently ignored.
    """

    def __init__(
        self,
        audit_log: Optional[AuditLog] = None,
        require_audit: bool = False,
    ) -> None:
        # token -> (WorkScope, expiry_unix_timestamp)
        self._registry: Dict[str, Tuple[WorkScope, float]] = {}
        self._lock = threading.Lock()
        self._audit: Optional[AuditLog] = audit_log
        self._require_audit: bool = require_audit

    # ── Token generation (public convenience) ─────────────────────────────────

    @staticmethod
    def generate_token() -> str:
        """
        Generate a high-entropy task token (UUID4).

        The token is not stored until :meth:`register_scope` is called.
        Never pass tokens to LLM prompts, external APIs, or user-facing logs.
        """
        return str(uuid.uuid4())

    # ── Registration (trusted internal callers only) ───────────────────────────

    def register_scope(
        self,
        token: str,
        work_scope: WorkScope,
        ttl_seconds: float = 3600.0,
    ) -> None:
        """
        Register a WorkScope under *token*.

        DEV-1.4 hardening
        -----------------
        - Token must be a valid UUID4 string.
        - Duplicate tokens are rejected under the lock.
        - Insertion and audit are protected by try/finally.  Any BaseException
          (including KeyboardInterrupt, SystemExit) triggers rollback.
        - When require_audit=True, AuditWriteError propagates after rollback.

        Parameters
        ----------
        token : str
            Opaque lookup key (UUID4 generated by :meth:`generate_token`).
        work_scope : WorkScope
            The scope to register.  Must be a valid WorkScope instance.
        ttl_seconds : float
            Time-to-live in seconds.  After this duration the token
            resolves to ``None``.

        Raises
        ------
        TypeError
            If *work_scope* is not a WorkScope instance.
        ValueError
            If *token* is not a valid UUID4 string, is duplicate, or
            *ttl_seconds* is non-positive.
        AuditWriteError
            If require_audit=True and the audit write fails (scope is
            rolled back before the error propagates).
        """
        if not isinstance(work_scope, WorkScope):
            raise TypeError(
                f"work_scope must be a WorkScope, got {type(work_scope).__name__}"
            )
        if not _is_valid_token(token):
            raise ValueError(
                "Token must be a non-empty UUID4 string "
                f"(got {token!r:.32})."
            )
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")

        expiry = time.time() + ttl_seconds
        _registered = False
        with self._lock:
            if token in self._registry:
                raise ValueError(
                    f"Token already registered (prefix={token[:8]!r})."
                )
            # ── Protected insertion ────────────────────────────────────────
            # Both the tentative insertion and the audit write happen inside
            # the same try/finally so that any BaseException (including
            # KeyboardInterrupt, SystemExit) triggers a rollback.
            try:
                self._registry[token] = (work_scope, expiry)
                _registered = True
                # Audit inside the lock so the event is recorded before the
                # caller's thread sees the registration complete.
                self._audit_event(
                    AuditEventType.SCOPE_REGISTERED,
                    work_scope=work_scope,
                    outcome="registered",
                    extra={"token_prefix": token[:8]},
                )
            except BaseException:
                # Always attempt cleanup — token is known even if _registered
                # was not set (e.g. KeyboardInterrupt during __setitem__).
                self._registry.pop(token, None)
                raise

        _log.info(
            "[DEV-REGISTRY] Registered scope %s for task %r (ttl=%.0fs)",
            work_scope.scope_id[:8], work_scope.task_id, ttl_seconds,
        )

    # ── Resolution (called per-request) ───────────────────────────────────────

    def resolve_scope(self, token: Optional[str]) -> Optional[WorkScope]:
        """
        Resolve a WorkScope from *token*.

        Parameters
        ----------
        token : str or None
            The lookup token from
            ``AgentRequest.metadata["dev_task_token"]``.  May be ``None``,
            empty, or any arbitrary string — all non-registered values
            return ``None`` (fail closed).

        Returns
        -------
        WorkScope or None
            The registered WorkScope if the token is valid and not expired.
            ``None`` in all other cases (unknown, expired, revoked,
            non-string).
        """
        if not isinstance(token, str) or not token:
            return None

        with self._lock:
            entry = self._registry.get(token)
            if entry is None:
                self._audit_event(
                    AuditEventType.SCOPE_RESOLVE_FAIL,
                    outcome="unknown_token",
                    extra={"token_prefix": token[:8]},
                )
                return None

            work_scope, expiry = entry
            if time.time() > expiry:
                # Lazy expiry — remove from registry
                del self._registry[token]
                self._audit_event(
                    AuditEventType.SCOPE_EXPIRED,
                    work_scope=work_scope,
                    outcome="expired",
                    extra={"token_prefix": token[:8]},
                )
                _log.info(
                    "[DEV-REGISTRY] Token expired for scope %s task %r",
                    work_scope.scope_id[:8], work_scope.task_id,
                )
                return None

            if not work_scope.is_active:
                self._audit_event(
                    AuditEventType.SCOPE_RESOLVE_FAIL,
                    work_scope=work_scope,
                    outcome=f"scope_not_active:{work_scope.state.value}",
                    extra={"token_prefix": token[:8]},
                )
                return None

        self._audit_event(
            AuditEventType.SCOPE_RESOLVED,
            work_scope=work_scope,
            outcome="resolved",
            extra={"token_prefix": token[:8]},
        )
        return work_scope

    # ── Revocation ────────────────────────────────────────────────────────────

    def revoke_scope(self, token: str) -> bool:
        """
        Explicitly revoke a scope before its TTL expires.

        Parameters
        ----------
        token : str
            The token whose scope should be revoked.

        Returns
        -------
        bool
            ``True`` if a scope was found and removed, ``False`` if unknown.
        """
        with self._lock:
            entry = self._registry.pop(token, None)

        if entry is not None:
            work_scope, _ = entry
            self._audit_event(
                AuditEventType.SCOPE_REVOKED,
                work_scope=work_scope,
                outcome="revoked",
                extra={"token_prefix": token[:8]},
            )
            _log.info(
                "[DEV-REGISTRY] Revoked scope %s for task %r",
                work_scope.scope_id[:8], work_scope.task_id,
            )
            return True
        return False

    # ── Housekeeping ──────────────────────────────────────────────────────────

    def active_count(self) -> int:
        """Return the number of currently registered (possibly expired) tokens."""
        with self._lock:
            return len(self._registry)

    def gc(self) -> int:
        """Remove all expired tokens.  Returns the number removed."""
        now = time.time()
        with self._lock:
            expired = [t for t, (_, exp) in self._registry.items() if now > exp]
            for t in expired:
                del self._registry[t]
        return len(expired)

    # ── Private helpers ────────────────────────────────────────────────────────

    def _audit_event(
        self,
        event_type: AuditEventType,
        work_scope: Optional[WorkScope] = None,
        outcome: str = "",
        extra: Optional[dict] = None,
    ) -> None:
        """
        Append an audit record.

        When require_audit=True, AuditWriteError propagates to the caller.
        When require_audit=False, failures are logged and swallowed.
        """
        if self._audit is None:
            if self._require_audit:
                raise AuditWriteError(
                    "require_audit=True but no audit_log is configured."
                )
            return
        try:
            record = AuditRecord(
                event_type=event_type,
                outcome=outcome,
                project_id=(
                    work_scope.project_scope.scope_id if work_scope else ""
                ),
                task_id=work_scope.task_id if work_scope else "",
                agent_id=work_scope.agent_id if work_scope else "",
                scope_id=work_scope.scope_id if work_scope else "",
                extra=extra or {},
            )
            self._audit.append(record)
        except AuditWriteError:
            if self._require_audit:
                raise
            _log.warning("[DEV-REGISTRY] Audit write failed (non-required).")
        except Exception as exc:
            if self._require_audit:
                raise AuditWriteError(
                    f"Audit write failed: {exc}"
                ) from exc
            _log.warning("[DEV-REGISTRY] Audit write failed: %s", exc)

    # ── DEV-1.2: Trusted context issuance (SEC-3) ─────────────────────────────

    def issue_task_context(
        self,
        token: str,
        agent_id: str,
        ttl_seconds: float = 3600.0,
        request_id: str = "",
    ) -> DevTaskContext:
        """
        Issue a :class:`~core.development.dev_task_context.DevTaskContext`
        for the WorkScope registered under *token*.

        This is the SEC-3 closure.  The context binds the agent identity,
        task identity, project identity and optional request identity at
        issuance time — from the registry, not from caller-supplied metadata.

        Parameters
        ----------
        token : str
            A registered token.  Must correspond to a live, non-expired scope.
        agent_id : str
            The agent identifier set by trusted internal NEMO code.  Never
            derived from ``AgentRequest.metadata`` or LLM output.
        ttl_seconds : float
            Lifetime of the context (default: matches WorkScope TTL).
        request_id : str
            Optional AgentRequest.request_id to bind this context to a single
            request.  Empty means "valid for any request under this task".

        Returns
        -------
        DevTaskContext
            Immutable trusted context.

        Raises
        ------
        ValueError
            If the token is unknown, expired, or the scope is not active.
        """
        if not agent_id or not str(agent_id).strip():
            raise ValueError("agent_id must be a non-empty string.")

        # Resolve the live scope to extract identity information
        scope = self.resolve_scope(token)
        if scope is None:
            raise ValueError(
                f"Cannot issue DevTaskContext: token is unknown, expired, "
                f"or its scope is not active (token_prefix={token[:8]!r})."
            )

        now = time.time()
        ctx = DevTaskContext(
            context_id=str(uuid.uuid4()),
            task_token=token,
            intended_agent_id=agent_id,
            task_id=scope.task_id,
            project_id=scope.project_scope.scope_id,
            issued_at=now,
            expires_at=now + min(ttl_seconds, scope.expires_at - now),
            request_id=request_id,
        )
        _log.info(
            "[DEV-REGISTRY] Issued DevTaskContext %s for task %r agent %r",
            ctx.context_id[:8], ctx.task_id, agent_id,
        )
        return ctx

    def create_live_handle(
        self,
        context: DevTaskContext,
        enforcer: "Any",
    ) -> "Any":
        """
        Create a :class:`~core.development.live_auth_handle.LiveAuthHandle`
        wrapping *context* and this registry.

        This is the SEC-4 closure.  Every ``authorize()`` call on the handle
        re-resolves the scope from the registry — revocation is reflected
        immediately on the next authorization boundary.

        Parameters
        ----------
        context : DevTaskContext
            The trusted task context to wrap.
        enforcer : ScopeEnforcer
            The project-scope enforcer for path validation.

        Returns
        -------
        LiveAuthHandle
        """
        from core.development.live_auth_handle import LiveAuthHandle
        return LiveAuthHandle(context=context, enforcer=enforcer, registry=self)
