"""
core/external_api/confirmation_binding.py
===========================================
NEMO Phase 22C -- Confirmation Request Binding & In-Memory Confirmation Store

Binds user confirmations to exact operations and parameter fingerprints. Prevents
replay attacks, confirmation cross-contamination across operations, and confirmation
of denied policies.

Key Invariants:
  - A confirmation for operation A cannot authorize operation B
  - Expired confirmations are rejected
  - Cancelled confirmations are rejected
  - Policy denial CANNOT be overridden by confirmation
  - Credential possession is NOT confirmation
  - CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION = True
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

log = logging.getLogger("orbit.external_api.confirmation_binding")


# =============================================================================
# Invariant constants
# =============================================================================

CONFIRMATION_DOES_NOT_IMPLY_AUTHORIZATION: bool = True
POLICY_DENIAL_CANNOT_BE_OVERRIDDEN_BY_CONFIRMATION: bool = True
CREDENTIAL_POSSESSION_IS_NOT_CONFIRMATION: bool = True
DEFAULT_CONFIRMATION_TTL_SECONDS: float = 300.0


# =============================================================================
# Fingerprint Computation
# =============================================================================

def compute_request_fingerprint(
    method: str,
    path: str,
    params: Optional[Dict[str, Any]] = None,
    body: Optional[Any] = None,
) -> str:
    """
    Compute a deterministic SHA-256 fingerprint for an HTTP operation and its payload.

    Parameters
    ----------
    method : str
        HTTP method (case-insensitive).
    path : str
        Target endpoint path.
    params : Optional[Dict[str, Any]]
        Query or path parameters.
    body : Optional[Any]
        Request body (dict, list, str, or bytes).

    Returns
    -------
    str : SHA-256 hex digest.
    """
    canon_method = (method or "").strip().upper()
    canon_path = (path or "").strip()

    # Canonicalize params: sorted keys, str values
    canon_params = ""
    if params and isinstance(params, dict):
        sorted_pairs = sorted((str(k), str(v)) for k, v in params.items())
        canon_params = "&".join(f"{k}={v}" for k, v in sorted_pairs)

    # Canonicalize body: stable JSON serialization
    canon_body = ""
    if body is not None:
        if isinstance(body, (dict, list)):
            try:
                canon_body = json.dumps(body, sort_keys=True, separators=(",", ":"))
            except (TypeError, ValueError):
                canon_body = str(body)
        elif isinstance(body, bytes):
            canon_body = hashlib.sha256(body).hexdigest()
        else:
            canon_body = str(body)

    raw_payload = f"{canon_method}|{canon_path}|{canon_params}|{canon_body}"
    return hashlib.sha256(raw_payload.encode("utf-8")).hexdigest()


# =============================================================================
# Confirmation Request
# =============================================================================

@dataclass
class ConfirmationRequest:
    """
    Cryptographic-style binding representing a pending or resolved confirmation request.

    Attributes
    ----------
    binding_id : str
        Unique UUID4 binding token.
    catalog_id : str
        Catalog identifier associated with the operation.
    operation_id : str
        Target operation ID.
    method : str
        HTTP method.
    path : str
        Operation path.
    request_fingerprint : str
        SHA-256 canonical hash of the request parameters and body.
    created_at : float
        Creation timestamp.
    expires_at : float
        Expiration timestamp (created_at + TTL).
    policy_result_snapshot : dict
        Snapshot of policy decision at the time of request.
    confirmed : bool
        Whether the confirmation was granted.
    cancelled : bool
        Whether the confirmation was explicitly cancelled.
    """

    binding_id: str
    catalog_id: str
    operation_id: str
    method: str
    path: str
    request_fingerprint: str
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    policy_result_snapshot: Dict[str, Any] = field(default_factory=dict)
    confirmed: bool = False
    cancelled: bool = False

    def __post_init__(self) -> None:
        if self.expires_at <= 0.0:
            self.expires_at = self.created_at + DEFAULT_CONFIRMATION_TTL_SECONDS

    def is_expired(self, current_time: Optional[float] = None) -> bool:
        """True if the binding has exceeded its TTL."""
        now = current_time if current_time is not None else time.time()
        return now > self.expires_at

    def is_active(self, current_time: Optional[float] = None) -> bool:
        """True if the confirmation is pending, uncancelled, and not expired."""
        return (
            not self.confirmed
            and not self.cancelled
            and not self.is_expired(current_time)
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "binding_id": self.binding_id,
            "catalog_id": self.catalog_id,
            "operation_id": self.operation_id,
            "method": self.method,
            "path": self.path,
            "request_fingerprint": self.request_fingerprint,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "policy_result_snapshot": dict(self.policy_result_snapshot),
            "confirmed": self.confirmed,
            "cancelled": self.cancelled,
        }

    def __repr__(self) -> str:
        return (
            f"<ConfirmationRequest id={self.binding_id[:8]}.. "
            f"op={self.operation_id!r} confirmed={self.confirmed} "
            f"cancelled={self.cancelled} active={self.is_active()}>"
        )


# =============================================================================
# Confirmation Store
# =============================================================================

class ConfirmationStore:
    """
    In-memory thread-safe store for confirmation bindings.

    Enforces invariants:
      - Expired confirmations cannot be confirmed.
      - Cancelled confirmations cannot be confirmed.
      - Mismatched fingerprints cannot confirm an operation.
      - Policy denials cannot be confirmed under any circumstances.
    """

    def __init__(self, default_ttl: float = DEFAULT_CONFIRMATION_TTL_SECONDS) -> None:
        self.default_ttl = default_ttl
        self._requests: Dict[str, ConfirmationRequest] = {}
        self._lock = threading.Lock()

    def create(
        self,
        catalog_id: str,
        operation_id: str,
        method: str,
        path: str,
        request_fingerprint: str,
        policy_result_snapshot: Optional[Dict[str, Any]] = None,
        ttl_seconds: Optional[float] = None,
    ) -> ConfirmationRequest:
        """
        Create and record a new confirmation request binding.

        Returns
        -------
        ConfirmationRequest
        """
        now = time.time()
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl
        binding_id = str(uuid.uuid4())

        req = ConfirmationRequest(
            binding_id=binding_id,
            catalog_id=catalog_id,
            operation_id=operation_id,
            method=method,
            path=path,
            request_fingerprint=request_fingerprint,
            created_at=now,
            expires_at=now + ttl,
            policy_result_snapshot=policy_result_snapshot or {},
            confirmed=False,
            cancelled=False,
        )

        with self._lock:
            self._requests[binding_id] = req

        log.debug(
            "[CONFIRM_BIND] Created confirmation %s for op=%r fingerprint=%s",
            binding_id, operation_id, request_fingerprint[:12],
        )
        return req

    def confirm(
        self,
        binding_id: str,
        operation_fingerprint: str,
        current_time: Optional[float] = None,
    ) -> bool:
        """
        Confirm a pending confirmation binding.

        Must satisfy all conditions:
          1. Binding exists.
          2. Not already cancelled.
          3. Not expired.
          4. Policy result snapshot was NOT denied (policy_allowed is not False).
          5. Request fingerprint matches exactly.
          6. Not already confirmed (single-use semantics).

        Returns
        -------
        bool : True if confirmation succeeded, False otherwise.
        """
        with self._lock:
            req = self._requests.get(binding_id)
            if req is None:
                log.warning("[CONFIRM_BIND] Confirm failed: binding %r not found", binding_id)
                return False

            if req.cancelled:
                log.warning("[CONFIRM_BIND] Confirm failed: binding %r was cancelled", binding_id)
                return False

            if req.is_expired(current_time):
                log.warning("[CONFIRM_BIND] Confirm failed: binding %r has expired", binding_id)
                return False

            if req.confirmed:
                log.warning("[CONFIRM_BIND] Confirm failed: binding %r already confirmed", binding_id)
                return False

            # Invariant: Policy denial CANNOT be overridden by confirmation
            snapshot = req.policy_result_snapshot
            if snapshot and snapshot.get("policy_allowed") is False:
                log.warning(
                    "[CONFIRM_BIND] Security rejection: Policy denial cannot be confirmed for %r",
                    binding_id,
                )
                return False

            # Invariant: Fingerprint must match exactly
            if req.request_fingerprint != operation_fingerprint:
                log.warning(
                    "[CONFIRM_BIND] Fingerprint mismatch for %r: expected %s, got %s",
                    binding_id, req.request_fingerprint[:12], operation_fingerprint[:12],
                )
                return False

            # Successfully confirmed
            req.confirmed = True
            log.info("[CONFIRM_BIND] Successfully confirmed binding %r", binding_id)
            return True

    def cancel(self, binding_id: str) -> bool:
        """
        Explicitly cancel a confirmation request.

        Returns True if binding existed and was cancelled, False otherwise.
        """
        with self._lock:
            req = self._requests.get(binding_id)
            if req is None:
                return False
            if req.cancelled:
                return False
            req.cancelled = True
            log.info("[CONFIRM_BIND] Cancelled confirmation binding %r", binding_id)
            return True

    def get(self, binding_id: str) -> Optional[ConfirmationRequest]:
        """Lookup a confirmation request by binding_id."""
        with self._lock:
            return self._requests.get(binding_id)

    def is_expired(self, binding_id: str, current_time: Optional[float] = None) -> bool:
        """Check if a binding exists and is expired. Returns True if nonexistent."""
        with self._lock:
            req = self._requests.get(binding_id)
            if req is None:
                return True
            return req.is_expired(current_time)

    def prune_expired(self, current_time: Optional[float] = None) -> int:
        """Remove expired bindings from memory. Returns count of removed items."""
        now = current_time if current_time is not None else time.time()
        with self._lock:
            expired_keys = [
                k for k, v in self._requests.items()
                if v.is_expired(now)
            ]
            for k in expired_keys:
                del self._requests[k]
        return len(expired_keys)

    def clear(self) -> None:
        """Clear all bindings from memory."""
        with self._lock:
            self._requests.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._requests)
