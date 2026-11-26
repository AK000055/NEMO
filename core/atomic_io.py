"""
core/atomic_io.py
=================
NEMO Phase 26I — Atomic filesystem I/O helpers.

Provides retry-with-backoff around ``os.replace()`` to mitigate transient
Windows ``PermissionError`` (WinError 5) / file-locking races caused by
concurrent readers, indexers, or antivirus scanners.
"""
from __future__ import annotations

import errno
import os
import time
from typing import Union

PathLikeStr = Union[str, os.PathLike]

_TRANSIENT_ERRNOS = frozenset({errno.EACCES, errno.EPERM, errno.EBUSY})
_TRANSIENT_WINERRORS = frozenset({5, 32})  # ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION


def _is_transient_replace_error(exc: OSError) -> bool:
    """Return True only for permission/sharing lock errors worth retrying."""
    if isinstance(exc, PermissionError):
        return True
    winerr = getattr(exc, "winerror", None)
    if winerr in _TRANSIENT_WINERRORS:
        return True
    if getattr(exc, "errno", None) in _TRANSIENT_ERRNOS:
        return True
    return False


def _cleanup_orphaned_src(src: PathLikeStr) -> None:
    """Best-effort removal of orphaned temp *src* file without touching *dst*."""
    try:
        if os.path.isfile(src):
            os.unlink(src)
    except OSError:
        pass


def atomic_replace(
    src: PathLikeStr,
    dst: PathLikeStr,
    max_retries: int = 5,
    base_delay: float = 0.02,
) -> None:
    """
    Atomic file replace with exponential backoff for transient Windows locking.

    - ``FileNotFoundError`` (missing ``src``) raises immediately without retry.
    - Retries only ``PermissionError`` or transient sharing ``OSError``
      (WinError 5/32 or EACCES/EPERM/EBUSY).
    - Removes orphaned ``src`` temp file if final attempt fails (never touches ``dst``).
    """
    if max_retries < 1:
        raise ValueError(f"max_retries must be >= 1, got {max_retries}")

    for attempt in range(max_retries):
        try:
            os.replace(src, dst)
            return
        except FileNotFoundError:
            raise
        except OSError as exc:
            if not _is_transient_replace_error(exc) or attempt >= max_retries - 1:
                _cleanup_orphaned_src(src)
                raise
            delay = base_delay * (2 ** attempt)
            time.sleep(delay)
    _cleanup_orphaned_src(src)
    raise RuntimeError(f"atomic_replace failed after {max_retries} attempts: {src} -> {dst}")
