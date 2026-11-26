"""
core.development.fingerprint — Canonical operation fingerprinting.

Each fingerprint deterministically encodes the full identity of a proposed
development operation.  It is used as the ``operation_fingerprint`` argument
to ``DurableConfirmationStore.consume()``, preventing confirmation replay and
substitution attacks.

Schema versions
---------------
dfp1 (deprecated, backward-compatible)
    Original pipe-delimited 10-field format.  Retained for compatibility with
    any ``DurableConfirmationStore`` records already written with dfp1.
    May produce ambiguous fingerprints if ``agent_id`` or ``task_id`` contain
    the ``|`` delimiter.  **New code must use dfp2.**

dfp2 (current, default)
    Canonical JSON serialization with deterministic sorted keys.
    Eliminates all delimiter-ambiguity attacks: each field is an independent
    JSON value with strict type and boundary.
    Schema::

        {
          "v":        "dfp2",
          "project":  "<ProjectScope.scope_id or empty>",
          "scope":    "<WorkScope.scope_id>",
          "agent":    "<agent_id>",
          "task":     "<task_id>",
          "op":       "<OperationType.value>",
          "path":     "<canonical_lowercased_path or null>",
          "argv":     [<arg>, ...] or null,
          "content":  "<SHA-256 hex of content bytes or null>",
          "wdir":     "<canonical_lowercased_wdir or null>",
          "policy":   "<policy_version>"
        }

    The hash is SHA-256 of the UTF-8-encoded canonical JSON (sorted keys,
    no extra whitespace, ASCII-safe).

Operator display
----------------
:func:`compute_dev_fingerprint` returns a :class:`FingerprintResult` with
both the raw fingerprint string (for DCS) and a human-readable summary
(for the confirmation prompt).  Operators must never be shown only an opaque
hash as the entire approval request.

Security notes
--------------
- Do NOT include secrets, credentials, raw file content, or task tokens.
- content_digest is a hash of content, not the content itself.
- Fingerprints are deterministic: identical inputs always produce identical output.
- Different argument orderings, paths, or content always produce different
  fingerprints.
- dfp2 uses structured JSON: values containing ``|`` cannot cause ambiguity.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from core.development.execution_policy import OperationType, POLICY_VERSION


FINGERPRINT_VERSION: str = "dfp2"   # current schema version
FINGERPRINT_VERSION_LEGACY: str = "dfp1"  # retained for backward compatibility


# ── Helpers ───────────────────────────────────────────────────────────────────

def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(obj: object) -> str:
    """Return a deterministic, ASCII-safe, compact JSON string."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def canonical_windows_path(p: "str | Path") -> str:
    """
    Return the canonical path string for use in fingerprints.

    Uses ``Path.resolve()`` which:

    - Dereferences symlinks and NTFS junctions at resolution time.
    - Produces an absolute path.
    - Normalises the drive letter on Windows.

    The result is lowercased for case-insensitive comparison (NTFS default).

    R-FS-1: ``resolve()`` is called at fingerprint time.  A junction swap
    after this point is **not** reflected in the fingerprint.
    """
    return str(Path(p).resolve()).lower()


# ── Result type ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class FingerprintResult:
    """
    Result of :func:`compute_dev_fingerprint`.

    Attributes
    ----------
    fingerprint : str
        Opaque fingerprint string.  Pass to DCS as ``operation_fingerprint``.
        Format: ``"dfp2:<sha256hex>"`` for current schema.
    display_summary : str
        Human-readable multi-line summary for operator confirmation prompts.
        Never show operators only the raw fingerprint.
    schema_version : str
        The fingerprint schema version used (``"dfp2"`` for new fingerprints).
    """

    fingerprint:     str
    display_summary: str
    schema_version:  str = FINGERPRINT_VERSION


# ── Main API ──────────────────────────────────────────────────────────────────

def compute_dev_fingerprint(
    *,
    scope_id: str,
    agent_id: str,
    task_id: str,
    op_type: OperationType,
    resolved_path: "Optional[str | Path]" = None,
    argv: Optional[List[str]] = None,
    content: Optional[bytes] = None,
    working_dir: "Optional[str | Path]" = None,
    policy_version: str = POLICY_VERSION,
    project_id: str = "",
) -> FingerprintResult:
    """
    Compute a canonical, deterministic operation fingerprint (dfp2 schema).

    Parameters
    ----------
    scope_id : str
        ``WorkScope.scope_id`` — binds this confirmation to a specific scope.
    agent_id : str
        Agent identity — prevents cross-agent replay.
    task_id : str
        Task identity — prevents cross-task replay.
    op_type : OperationType
        The operation type — prevents substitution attacks.
    resolved_path : str or Path, optional
        The canonical resolved target path.  Must already be resolved by
        :meth:`~core.development.scope_enforcer.ScopeEnforcer.check_path`.
    argv : list of str, optional
        Exact argument array for command operations.  Serialised via JSON
        to avoid any ambiguity from spaces or delimiters in arguments.
    content : bytes, optional
        Proposed file content for FILE_WRITE operations.  Only its SHA-256
        is stored — not the content itself.
    working_dir : str or Path, optional
        Working directory for command execution.
    policy_version : str
        Policy schema version — changes fingerprint on policy updates.
    project_id : str
        ``ProjectScope.scope_id`` — additional project-level binding.

    Returns
    -------
    FingerprintResult
        Contains the opaque fingerprint string and a human-readable summary.

    Notes
    -----
    - Do NOT include secrets, credentials, task tokens, or raw file content.
    - The fingerprint is used as ``DCS.consume(operation_fingerprint=...)``.
    - Identical inputs always produce identical fingerprints (deterministic).
    - Different argument arrays always produce different fingerprints
      because JSON preserves element boundaries (spaces, pipes, quotes).
    - dfp2 uses structured JSON: ``|`` in any field cannot cause ambiguity.
    """
    # Normalise inputs
    path_str: Optional[str] = (
        canonical_windows_path(resolved_path)
        if resolved_path is not None
        else None
    )
    argv_list: Optional[List[str]] = list(argv) if argv else None
    content_digest: Optional[str] = (
        _sha256_hex(content) if content is not None else None
    )
    wdir_str: Optional[str] = (
        canonical_windows_path(working_dir)
        if working_dir is not None
        else None
    )

    # Build the structured fingerprint document (dfp2)
    doc = {
        "v":       FINGERPRINT_VERSION,
        "project": project_id or "",
        "scope":   scope_id,
        "agent":   agent_id,
        "task":    task_id,
        "op":      op_type.value,
        "path":    path_str,
        "argv":    argv_list,
        "content": content_digest,
        "wdir":    wdir_str,
        "policy":  policy_version,
    }

    canonical = _canonical_json(doc)
    digest = _sha256_hex(canonical.encode("utf-8"))
    fingerprint = f"dfp2:{digest}"

    # Build human-readable summary (never present opaque hash as sole output)
    content_summary = (
        f"SHA-256: {content_digest[:16]}… ({len(content):,} bytes)"
        if content is not None
        else "(none)"
    )
    argv_display  = json.dumps(argv_list) if argv_list else "(none)"
    path_display  = path_str  if path_str  is not None else "(none)"
    wdir_display  = wdir_str  if wdir_str  is not None else "(none)"

    _W = 52  # column width for the display table

    def _row(label: str, value: str) -> str:
        v = value[:_W - 1] if len(value) > _W - 1 else value
        return f"│  {label:<13}{v:<{_W}}│"

    display_summary = "\n".join([
        "┌─ DEVELOPMENT OPERATION ─────────────────────────────────────────────┐",
        _row("Operation:", op_type.value),
        _row("Path:", path_display),
        _row("Content:", content_summary),
        _row("Command:", argv_display),
        _row("WorkDir:", wdir_display),
        _row("Task:", task_id),
        _row("Agent:", agent_id),
        _row("Scope:", scope_id[:12] + "…"),
        _row("Project:", (project_id[:12] + "…") if project_id else "(none)"),
        _row("Policy:", policy_version),
        _row("Schema:", FINGERPRINT_VERSION),
        "└─────────────────────────────────────────────────────────────────────┘",
    ])

    return FingerprintResult(
        fingerprint=fingerprint,
        display_summary=display_summary,
        schema_version=FINGERPRINT_VERSION,
    )


def compute_dev_fingerprint_legacy(
    *,
    scope_id: str,
    agent_id: str,
    task_id: str,
    op_type: OperationType,
    resolved_path: "Optional[str | Path]" = None,
    argv: Optional[List[str]] = None,
    content: Optional[bytes] = None,
    working_dir: "Optional[str | Path]" = None,
    policy_version: str = POLICY_VERSION,
) -> FingerprintResult:
    """
    Compute a dfp1 (legacy pipe-delimited) fingerprint.

    .. deprecated::
        Use :func:`compute_dev_fingerprint` (dfp2) for all new code.
        dfp1 is provided only to verify or compare fingerprints stored before
        DEV-1.2.  Do not use dfp1 for new confirmation requests.

    dfp1 has a known limitation: if ``agent_id`` or ``task_id`` contain
    the ``|`` delimiter, the fingerprint becomes ambiguous.  dfp2 eliminates
    this by using structured JSON.

    Returns
    -------
    FingerprintResult
        ``fingerprint`` is in the original ``dfp1|...|...`` pipe format.
        ``schema_version`` is ``"dfp1"``.
    """
    def _argv_hash_legacy(argv_l: List[str]) -> str:
        canonical = json.dumps(argv_l, ensure_ascii=True, separators=(",", ":"))
        return _sha256_hex(canonical.encode("utf-8"))

    def _path_hash_legacy(path_s: Optional[str]) -> str:
        if path_s is None or path_s == "none":
            return "none"
        return _sha256_hex(path_s.encode("utf-8"))

    path_str = (
        canonical_windows_path(resolved_path)
        if resolved_path is not None
        else "none"
    )
    argv_list: List[str] = list(argv) if argv else []
    argv_h    = _argv_hash_legacy(argv_list)
    content_digest = _sha256_hex(content) if content is not None else "none"
    wdir_str = (
        canonical_windows_path(working_dir)
        if working_dir is not None
        else "none"
    )
    wdir_hash = _path_hash_legacy(wdir_str)

    parts = [
        FINGERPRINT_VERSION_LEGACY,
        scope_id,
        agent_id,
        task_id,
        op_type.value,
        path_str,
        argv_h,
        content_digest,
        policy_version,
        wdir_hash,
    ]
    fingerprint = "|".join(parts)

    content_summary = (
        f"SHA-256: {content_digest[:16]}… ({len(content):,} bytes)"
        if content is not None
        else "(none)"
    )
    argv_display = json.dumps(argv_list) if argv_list else "(none)"
    path_display = path_str  if path_str  != "none" else "(none)"
    wdir_display = wdir_str  if wdir_str  != "none" else "(none)"

    _W = 52

    def _row(label: str, value: str) -> str:
        v = value[:_W - 1] if len(value) > _W - 1 else value
        return f"│  {label:<13}{v:<{_W}}│"

    display_summary = "\n".join([
        "┌─ DEVELOPMENT OPERATION (dfp1 — LEGACY) ────────────────────────────┐",
        _row("Operation:", op_type.value),
        _row("Path:", path_display),
        _row("Content:", content_summary),
        _row("Command:", argv_display),
        _row("WorkDir:", wdir_display),
        _row("Task:", task_id),
        _row("Agent:", agent_id),
        _row("Scope:", scope_id[:12] + "…"),
        _row("Policy:", policy_version),
        "└─────────────────────────────────────────────────────────────────────┘",
    ])

    return FingerprintResult(
        fingerprint=fingerprint,
        display_summary=display_summary,
        schema_version=FINGERPRINT_VERSION_LEGACY,
    )
