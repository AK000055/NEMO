"""
core.development.io_broker — DevIOBroker: authorised I/O boundary for dev skills.

DevIOBroker wraps file-system operations with pre-operation authorization
checks using a LiveAuthHandle.  Every relevant read and write boundary calls
authorize() before performing I/O, ensuring that:

- Operations are within the permitted scope.
- Paths are contained within the project root.
- Authorization is re-validated on every call (not cached).
- Revocation is effective at the next operation boundary.

Security limitations (preserved from ScopeEnforcer documentation)
------------------------------------------------------------------
R-FS-1  TOCTOU: Path.resolve() + is_relative_to() do not prevent a
        directory junction swap between validation and the actual I/O call.
        Full mitigation requires handle-based directory operations.

R-FS-2  Unicode and alternate data stream evasion is blocked via
        resolve() and ADS colon-detection; path normalization occurs
        before every authorization check.

Threat model note
-----------------
Python-level broker checks do NOT prevent a malicious skill from importing
pathlib/os directly and bypassing the broker entirely.  The broker enforces
the authorization contract for cooperative, correctly-implemented skills.
Sandboxing (e.g. OS process isolation) is required to prevent adversarial
skill bypass — deferred to a future hardening phase (R-PY-1).
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional, Union

from core.development.execution_policy import OperationType

_log = logging.getLogger("orbit.development.io_broker")


class DevIOBrokerError(Exception):
    """Raised when an I/O operation cannot be performed safely."""


class DevIOBroker:
    """
    Authorised I/O boundary for development skills.

    Every public method calls ``live_handle.authorize()`` before performing
    any filesystem operation.  Failure modes:

    - No live_handle provided: all operations raise DevIOBrokerError.
    - Authorization denied: raises DevIOBrokerError with the denial reason.
    - Path outside project root: raises DevIOBrokerError (enforced by handle).
    - Disallowed operation type: raises DevIOBrokerError.

    Parameters
    ----------
    live_handle : Any
        A :class:`~core.development.live_auth_handle.LiveAuthHandle` instance.
        Must be non-None for any operation to proceed.
    agent_id : str
        The agent identifier used for authorization checks.
    """

    def __init__(
        self,
        live_handle: Optional[Any] = None,
        agent_id: str = "default",
    ) -> None:
        self._handle = live_handle
        self._agent_id = agent_id

    # ── Public I/O API ─────────────────────────────────────────────────────────

    def read_file(self, path: Union[str, Path]) -> bytes:
        """
        Read a file after authorizing the operation.

        Parameters
        ----------
        path : str or Path
            Path to read.  Must be within the authorized project scope.

        Returns
        -------
        bytes
            Raw file contents.

        Raises
        ------
        DevIOBrokerError
            If authorization fails or no live_handle is set.
        FileNotFoundError
            If the path does not exist (authorization passed).
        """
        resolved = self._authorize_path(OperationType.FILE_READ, path)
        try:
            return resolved.read_bytes()
        except (OSError, IOError) as exc:
            raise DevIOBrokerError(
                f"read_file failed for {path!r}: {exc}"
            ) from exc

    def write_file(
        self,
        path: Union[str, Path],
        content: bytes,
        *,
        create_dirs: bool = False,
    ) -> None:
        """
        Write bytes to a file after authorizing the operation.

        Parameters
        ----------
        path : str or Path
            Destination path.  Must be within the authorized project scope.
        content : bytes
            Content to write.
        create_dirs : bool
            If True, create parent directories as needed (also authorized).

        Raises
        ------
        DevIOBrokerError
            If authorization fails or no live_handle is set.
        """
        resolved = self._authorize_path(OperationType.FILE_WRITE, path)
        if create_dirs:
            # Authorize the directory creation before creating it
            self._authorize_path(OperationType.DIRECTORY_CREATE, resolved.parent)
            try:
                resolved.parent.mkdir(parents=True, exist_ok=True)
            except (OSError, IOError) as exc:
                raise DevIOBrokerError(
                    f"mkdir failed for {resolved.parent!r}: {exc}"
                ) from exc
        try:
            resolved.write_bytes(content)
        except (OSError, IOError) as exc:
            raise DevIOBrokerError(
                f"write_file failed for {path!r}: {exc}"
            ) from exc

    def read_text(
        self,
        path: Union[str, Path],
        encoding: str = "utf-8",
    ) -> str:
        """Read a text file after authorization."""
        resolved = self._authorize_path(OperationType.FILE_READ, path)
        try:
            return resolved.read_text(encoding=encoding)
        except (OSError, IOError) as exc:
            raise DevIOBrokerError(
                f"read_text failed for {path!r}: {exc}"
            ) from exc

    def write_text(
        self,
        path: Union[str, Path],
        content: str,
        encoding: str = "utf-8",
        *,
        create_dirs: bool = False,
    ) -> None:
        """Write text to a file after authorization."""
        resolved = self._authorize_path(OperationType.FILE_WRITE, path)
        if create_dirs:
            self._authorize_path(OperationType.DIRECTORY_CREATE, resolved.parent)
            try:
                resolved.parent.mkdir(parents=True, exist_ok=True)
            except (OSError, IOError) as exc:
                raise DevIOBrokerError(
                    f"mkdir failed for {resolved.parent!r}: {exc}"
                ) from exc
        try:
            resolved.write_text(content, encoding=encoding)
        except (OSError, IOError) as exc:
            raise DevIOBrokerError(
                f"write_text failed for {path!r}: {exc}"
            ) from exc

    def make_directory(self, path: Union[str, Path]) -> None:
        """Create a directory after authorization."""
        resolved = self._authorize_path(OperationType.DIRECTORY_CREATE, path)
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except (OSError, IOError) as exc:
            raise DevIOBrokerError(
                f"make_directory failed for {path!r}: {exc}"
            ) from exc

    def analyze_code(
        self,
        path: Union[str, Path, None],
    ) -> Optional[bytes]:
        """
        Read a source file for analysis after authorization.

        Parameters
        ----------
        path : str, Path, or None
            Path to analyze.  Returns None if path is None.

        Returns
        -------
        bytes or None
        """
        if path is None:
            return None
        resolved = self._authorize_path(OperationType.CODE_ANALYZE, path)
        try:
            return resolved.read_bytes()
        except (OSError, IOError) as exc:
            raise DevIOBrokerError(
                f"analyze_code failed for {path!r}: {exc}"
            ) from exc

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _authorize_path(
        self,
        op: OperationType,
        path: Union[str, Path],
    ) -> Path:
        """
        Authorize *op* on *path* via the live handle.

        Returns the resolved absolute path returned by the handle.
        Raises DevIOBrokerError on any failure.
        """
        if self._handle is None:
            raise DevIOBrokerError(
                "DevIOBroker has no live_handle — cannot authorize any operation. "
                "This broker instance was constructed without an authorization handle."
            )
        try:
            from core.development.live_auth_handle import LiveAuthError
            result = self._handle.authorize(
                op,
                path=path,
                agent_id=self._agent_id,
            )
        except LiveAuthError as exc:
            raise DevIOBrokerError(
                f"Authorization denied for {op.name} on {path!r}: {exc}"
            ) from exc
        except Exception as exc:
            raise DevIOBrokerError(
                f"Authorization error for {op.name} on {path!r}: {exc}"
            ) from exc

        if result is None:
            raise DevIOBrokerError(
                f"Authorization returned None for {op.name} on {path!r} — "
                "operation denied (fail closed)."
            )
        return result
