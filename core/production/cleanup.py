"""
NEMO — core/production/cleanup.py
====================================
Temporary data lifecycle management.

Only files in the temp/ directory are ever automatically deleted.

The following directories are NEVER touched:
  data/              — user data
  logs/              — log files
  config.json        — configuration
  data/user_intelligence/ — learning data
  knowledge/         — knowledge base

Cleanup removes files that exceed the configured max age.
Directories are only removed if they become empty after cleanup.
"""
from __future__ import annotations

import atexit
import logging
import time
from pathlib import Path
from typing import Optional

from core.production.resource_limits import ResourceLimits

_log = logging.getLogger("orbit.production.cleanup")


def cleanup_temp_dir(
    temp_dir:        Path,
    max_age_hours:   int = 24,
    dry_run:         bool = False,
) -> dict:
    """
    Remove files from `temp_dir` that are older than `max_age_hours`.

    Parameters
    ----------
    temp_dir:
        The temporary directory to clean. Must be within the project root.
    max_age_hours:
        Files older than this many hours are removed.
    dry_run:
        If True, report what would be deleted without actually deleting.

    Returns
    -------
    dict with keys:
        'deleted'   : count of deleted files
        'errors'    : count of deletion errors
        'bytes_freed': total bytes freed
    """
    result = {"deleted": 0, "errors": 0, "bytes_freed": 0}

    if not temp_dir.exists():
        return result

    max_age_seconds = max_age_hours * 3600
    now = time.time()

    for item in temp_dir.iterdir():
        if not item.is_file():
            continue
        try:
            age = now - item.stat().st_mtime
            if age > max_age_seconds:
                size = item.stat().st_size
                if not dry_run:
                    item.unlink()
                result["deleted"] += 1
                result["bytes_freed"] += size
                _log.debug("Cleaned temp file: %s (age %.1fh)", item.name, age / 3600)
        except OSError as exc:
            result["errors"] += 1
            _log.warning("Could not clean temp file %s: %s", item.name, exc)

    return result


def startup_cleanup(limits: Optional[ResourceLimits] = None, temp_dir: Optional[Path] = None) -> dict:
    """
    Perform cleanup at NEMO startup.

    Removes temp files older than the configured max age.
    Never touches user data, logs, or configuration.

    Parameters
    ----------
    limits:
        ResourceLimits with temp_file_max_age_hours. Uses defaults if None.
    temp_dir:
        Override the temp directory path for testing.
    """
    if limits is None:
        limits = ResourceLimits()
    if temp_dir is None:
        from core.production.paths import get_temp_dir
        temp_dir = get_temp_dir()

    try:
        result = cleanup_temp_dir(temp_dir, max_age_hours=limits.temp_file_max_age_hours)
        if result["deleted"] > 0:
            freed_kb = result["bytes_freed"] / 1024
            _log.info(
                "Startup cleanup: removed %d temp file(s), freed %.1f KB.",
                result["deleted"], freed_kb,
            )
        return result
    except Exception as exc:
        _log.warning("Startup cleanup failed (non-fatal): %s", exc)
        return {"deleted": 0, "errors": 1, "bytes_freed": 0}


def register_shutdown_cleanup(limits: Optional[ResourceLimits] = None, temp_dir: Optional[Path] = None) -> None:
    """
    Register a best-effort cleanup to run at NEMO shutdown via atexit.
    """
    def _shutdown_cleanup():
        try:
            _td = temp_dir
            if _td is None:
                from core.production.paths import get_temp_dir
                _td = get_temp_dir()
            _lim = limits or ResourceLimits()
            cleanup_temp_dir(_td, max_age_hours=_lim.temp_file_max_age_hours)
        except Exception:
            pass  # shutdown cleanup is best-effort

    atexit.register(_shutdown_cleanup)
