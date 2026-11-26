"""
core.development.project_scope — Operator-approved project boundary.

A ProjectScope represents the filesystem root within which all development
operations for a given project are authorised to occur.  It is established
by trusted operator code at session start-up — never derived from user text
or LLM output.

Security notes
--------------
- The project root is resolved via Path.resolve() at construction time.
- Relative paths, nonexistent directories, and paths that resolve to
  filesystem roots are rejected.
- R-FS-1 / R-FS-2: Path.resolve() protects against traversal and
  symlink/junction attacks AT construction time only.  See ScopeEnforcer
  for runtime enforcement and the documented residual risks.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Any, Optional


# Windows reserved device names (must not appear as any path component)
_WINDOWS_RESERVED = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ProjectScope:
    """
    Immutable descriptor of an operator-approved project boundary.

    Attributes
    ----------
    name : str
        Human-readable project name (e.g. ``"orbit"``).
    root : Path
        Canonical absolute path to the project root directory.
        Resolved and validated at construction time.
    scope_id : str
        Unique identifier for this ProjectScope instance (UUID4).
    metadata : dict
        Optional operator-supplied key/value metadata (e.g. version, tags).
        Not used for security decisions.
    """

    name:     str
    root:     Path
    scope_id: str            = field(default_factory=lambda: str(uuid.uuid4()))
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # --- Validate name ---------------------------------------------------
        if not self.name or not str(self.name).strip():
            raise ValueError("ProjectScope.name must be a non-empty string.")

        # --- Resolve and validate root ---------------------------------------
        try:
            resolved = Path(self.root).resolve()
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"ProjectScope.root is not a valid path: {exc}"
            ) from exc

        # Must be absolute after resolution
        if not resolved.is_absolute():
            raise ValueError(
                f"ProjectScope.root did not resolve to an absolute path: {resolved}"
            )

        # Must exist and be a directory
        if not resolved.exists():
            raise ValueError(f"ProjectScope.root does not exist: {resolved}")
        if not resolved.is_dir():
            raise ValueError(
                f"ProjectScope.root is not a directory: {resolved}"
            )

        # Reject filesystem roots (C:\, /, etc.) — far too broad
        if resolved == resolved.parent:
            raise ValueError(
                f"ProjectScope.root must not be a filesystem root: {resolved}"
            )

        # Reject Windows reserved device names in any path component
        for part in resolved.parts:
            # Skip bare drive roots such as "C:\\"
            if len(part) <= 3 and part.endswith("\\"):
                continue
            if _WINDOWS_RESERVED.match(part):
                raise ValueError(
                    f"ProjectScope.root contains a reserved device name: {part!r}"
                )

        # Persist the resolved path (frozen dataclass — bypass via object.__setattr__)
        object.__setattr__(self, "root", resolved)

    # ── Factory -----------------------------------------------------------

    @classmethod
    def create(
        cls,
        name: str,
        root: "str | Path",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "ProjectScope":
        """
        Preferred factory for creating a :class:`ProjectScope`.

        Parameters
        ----------
        name : str
            Project name.  Must be non-empty.
        root : str or Path
            Path to the project directory.  Must exist and be a directory.
        metadata : dict, optional
            Arbitrary operator-supplied metadata.

        Returns
        -------
        ProjectScope
            Validated immutable project scope.

        Raises
        ------
        ValueError
            If *name* or *root* are invalid.
        """
        return cls(name=name, root=Path(root), metadata=metadata or {})

    # ── Helpers -----------------------------------------------------------

    def contains(self, path: Path) -> bool:
        """
        Return ``True`` if *path* (already resolved by the caller) sits
        inside this project root.

        Does **not** call :meth:`Path.resolve` itself — the caller is
        responsible for prior resolution.  Uses ``is_relative_to`` which
        performs a case-sensitive comparison on POSIX and an equivalent
        string comparison on Windows (Python normalises the drive letter).
        """
        try:
            return path.is_relative_to(self.root)
        except AttributeError:
            # Fallback for Python < 3.9
            try:
                path.relative_to(self.root)
                return True
            except ValueError:
                return False

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"ProjectScope(name={self.name!r}, root={self.root!r}, "
            f"scope_id={self.scope_id[:8]})"
        )
