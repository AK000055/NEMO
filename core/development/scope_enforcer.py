"""
core.development.scope_enforcer — Centralised authorisation enforcement.

ScopeEnforcer validates paths and operations at execution-time boundaries.
It is the last line of defence before any filesystem or execution action.

SECURITY LIMITATIONS — R-FS-1 and R-FS-2
-----------------------------------------
``Path.resolve()`` and ``is_relative_to()`` protect against:

  - Relative path traversal (``../../etc/passwd``)
  - Symlinks and NTFS junction attacks AT THE MOMENT OF THE CHECK

They do NOT protect against:

  R-FS-1  A directory junction or symlink swap performed AFTER
          ``Path.resolve()`` but BEFORE the actual filesystem operation
          (TOCTOU race).  Full mitigation requires handle-based directory
          operations — deferred to a future hardening phase.

  R-FS-2  If the directory passed to ``mkstemp()`` is itself a junction at
          creation time, the temp file may land outside the project root.
          Partial mitigation: validate the ``mkstemp`` directory via
          ``check_path()`` before calling ``mkstemp()``.

The initial DEV-1 through DEV-4 threat model assumes a cooperative
filesystem without an adversarial concurrent process planting junctions
between validation and operation.  R-FS-1 and R-FS-2 are known residual
risks, explicitly documented and deferred.

Do NOT remove these comments or claim race-free filesystem isolation.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Optional, TYPE_CHECKING

from core.development.execution_policy import OperationType
from core.development.project_scope import ProjectScope

if TYPE_CHECKING:
    from core.development.work_scope import WorkScope


# ── Windows-specific rejection patterns ───────────────────────────────────────

# Windows reserved device names (must not appear as any path component)
_RESERVED_NAMES = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)",
    re.IGNORECASE,
)

# Windows device path prefixes
_DEVICE_PATH_PREFIXES = (
    r"\\.\\ ",    # \\.\  — physical device paths
    r"\\\\.\\",   # \\.\  variant
    "/dev/",      # Unix device paths
)

# Normalised lower-case device prefixes for case-insensitive matching
_DEVICE_PATH_PREFIXES_LOWER = (
    "\\\\.\\",
    "//./",
    "/dev/",
)


class AuthorizationError(Exception):
    """Raised when a path or operation is not authorised."""


class ScopeEnforcer:
    """
    Centralised authorisation enforcement for development operations.

    Usage::

        enforcer = ScopeEnforcer(project_scope)
        resolved = enforcer.check_path(some_path, work_scope)
        enforcer.check_operation(OperationType.FILE_WRITE, some_path, work_scope)
    """

    def __init__(self, project_scope: ProjectScope) -> None:
        if not isinstance(project_scope, ProjectScope):
            raise TypeError("ScopeEnforcer requires a ProjectScope instance.")
        self._project = project_scope

    # ── Public API ─────────────────────────────────────────────────────────────

    def check_path(
        self,
        path: "str | Path",
        work_scope: "Optional[WorkScope]" = None,
    ) -> Path:
        """
        Validate that *path* is authorised within the project scope.

        Performs structural validation first (device paths, ADS, reserved
        names, null bytes, trailing dots/spaces), then resolves the path and
        checks the project-root boundary.

        Parameters
        ----------
        path : str or Path
            The path to validate.  May be relative or absolute.
        work_scope : WorkScope, optional
            If provided, also validates against WorkScope path permissions.

        Returns
        -------
        Path
            The resolved absolute canonical path.

        Raises
        ------
        AuthorizationError
            If the path fails any validation check.

        Notes
        -----
        R-FS-1: This check is valid at the moment it runs.  A concurrent
        junction swap after this call but before the actual filesystem
        operation is **not** prevented by this method.
        """
        raw = str(path)

        # 1. Device path prefixes
        self._reject_device_paths(raw)

        # 2. Alternate data streams (Windows ``file.txt:stream`` syntax)
        self._reject_ads(raw)

        # 3. Null bytes in path string
        if "\x00" in raw:
            raise AuthorizationError(
                f"Path contains a null byte: {raw!r}"
            )

        # 4. Resolve the path
        try:
            resolved = Path(raw).resolve()
        except (OSError, ValueError) as exc:
            raise AuthorizationError(
                f"Path cannot be resolved: {raw!r} — {exc}"
            ) from exc

        # 5. Validate each path component
        self._validate_components(resolved)

        # 6. Project-root boundary check (case-insensitive on Windows)
        self._check_within_project(resolved)

        # 7. WorkScope boundary check (if provided)
        if work_scope is not None:
            self._check_work_scope_path(resolved, work_scope)

        return resolved

    def check_operation(
        self,
        op: OperationType,
        path: "Optional[str | Path]",
        work_scope: "Optional[WorkScope]",
    ) -> "Optional[Path]":
        """
        Validate that *op* on *path* is authorised by *work_scope*.

        Parameters
        ----------
        op : OperationType
            The operation being requested.
        path : str or Path, optional
            The target path.  Required for file/directory operations.
        work_scope : WorkScope, optional
            The scope to validate against.  Must be active.

        Returns
        -------
        Path or None
            The resolved path if *path* was provided, else ``None``.

        Raises
        ------
        AuthorizationError
            If the operation or path is not authorised.
        """
        # Require an active WorkScope for all operations
        if work_scope is None:
            raise AuthorizationError(
                f"Operation {op.value!r} requires a WorkScope but none is present."
            )

        from core.development.work_scope import WorkScope as _WS
        if not isinstance(work_scope, _WS):
            raise AuthorizationError(
                f"work_scope must be a WorkScope instance, "
                f"got {type(work_scope).__name__}."
            )
        if not work_scope.is_active:
            raise AuthorizationError(
                f"WorkScope {work_scope.scope_id[:8]} is not active "
                f"(state={work_scope.state.value})."
            )
        if not work_scope.allows_operation(op):
            raise AuthorizationError(
                f"Operation {op.value!r} is not permitted by "
                f"WorkScope {work_scope.scope_id[:8]} "
                f"for task {work_scope.task_id!r}."
            )

        resolved_path: Optional[Path] = None
        if path is not None:
            resolved_path = self.check_path(path, work_scope)

        return resolved_path

    # ── Private helpers ────────────────────────────────────────────────────────

    def _reject_device_paths(self, raw: str) -> None:
        """Reject Windows physical-device paths and Unix /dev/ paths."""
        low = raw.lower().replace("/", "\\")
        for prefix in _DEVICE_PATH_PREFIXES_LOWER:
            norm_prefix = prefix.lower().replace("/", "\\")
            if low.startswith(norm_prefix):
                raise AuthorizationError(
                    f"Device paths are not permitted: {raw!r}"
                )

    def _reject_ads(self, raw: str) -> None:
        """
        Reject Windows Alternate Data Stream paths in any path component.

        DEV-1.2 (SEC-10): Extended from checking only ``Path(raw).name``
        to checking every non-drive path component.

        ADS marker is a colon ``:`` in a path component that is not a drive
        designator (e.g. ``C:``).  Examples rejected:

        - ``file.txt:stream``      — ADS on filename
        - ``dir:stream\\file.txt`` — ADS on intermediate directory
        - ``a:b:c``                — multiple colons

        Drive designators (``C:``, ``D:``, etc.) and UNC roots
        (``\\\\server\\share``) are explicitly preserved.

        Note: ``Path.resolve()`` is called *after* this check in
        ``check_path()``.  The raw string is checked first to catch ADS
        syntax that the OS might silently truncate at the colon on resolution.
        """
        # Normalise separators for analysis
        normalised = raw.replace("/", "\\")

        # Detect and skip UNC prefix: \\server\share
        # UNC roots have no colon in the server/share components.
        is_unc = normalised.startswith("\\\\")

        try:
            p = Path(raw)
            parts = p.parts
        except (TypeError, ValueError):
            # Unparseable path — let resolve() catch it
            return

        for i, part in enumerate(parts):
            # Skip bare drive roots such as "C:\\" (length ≤ 3, ends with backslash)
            if len(part) <= 3 and part.endswith("\\"):
                continue
            # Skip the UNC root component "\\server" or "\\\\server\\share" first part
            if is_unc and i == 0:
                continue
            # Skip pure drive-letter designators like "C:" (exactly 2 chars)
            if len(part) == 2 and part[1] == ":" and part[0].isalpha():
                continue
            # Any colon in a remaining component is an ADS indicator
            if ":" in part:
                raise AuthorizationError(
                    f"Windows Alternate Data Streams are not permitted: {raw!r} "
                    f"(ADS indicator in component {part!r})"
                )

    def _validate_components(self, resolved: Path) -> None:
        """Reject reserved names, trailing dots/spaces, and null bytes."""
        for part in resolved.parts:
            # Skip bare drive roots such as ``C:\\``
            if len(part) <= 3 and part.endswith("\\"):
                continue
            # Null bytes (defence-in-depth — already checked above)
            if "\x00" in part:
                raise AuthorizationError(
                    f"Path component contains a null byte: {part!r}"
                )
            # Trailing dots or spaces — Windows normalises these, causing confusion
            stripped = part.rstrip(". ")
            if stripped != part and stripped:  # don't reject drive roots
                raise AuthorizationError(
                    f"Path component has trailing dot or space: {part!r}"
                )
            # Windows reserved device names
            if _RESERVED_NAMES.match(part):
                raise AuthorizationError(
                    f"Path component is a reserved Windows device name: {part!r}"
                )

    def _check_within_project(self, resolved: Path) -> None:
        """
        Verify *resolved* sits inside the project root.

        On Windows, NTFS is case-insensitive by default so we compare
        lower-cased string forms.

        R-FS-1: This check is valid at the moment ``Path.resolve()`` ran.
        A junction swap after this point is **not** prevented here.
        """
        if sys.platform == "win32":
            try:
                Path(str(resolved).lower()).relative_to(
                    Path(str(self._project.root).lower())
                )
            except ValueError:
                raise AuthorizationError(
                    f"Path is outside the project root.\n"
                    f"  Path:    {resolved}\n"
                    f"  Project: {self._project.root}"
                )
        else:
            if not self._project.contains(resolved):
                raise AuthorizationError(
                    f"Path is outside the project root.\n"
                    f"  Path:    {resolved}\n"
                    f"  Project: {self._project.root}"
                )

    def _check_work_scope_path(
        self, resolved: Path, work_scope: "WorkScope"
    ) -> None:
        """Check *resolved* against WorkScope's path permissions."""
        from core.development.work_scope import WorkScope as _WS
        if isinstance(work_scope, _WS) and not work_scope.allows_path(resolved):
            raise AuthorizationError(
                f"Path {resolved} is not within the permitted paths of "
                f"WorkScope {work_scope.scope_id[:8]}."
            )
