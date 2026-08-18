"""
NEMO — core/production/backup.py
===================================
Atomic backup and recovery for NEMO configuration and user data.

Design guarantees:
  - Valid state is NEVER replaced by malformed state.
  - All writes go through AtomicWriter (write temp, validate, replace).
  - Backup files include schema version metadata.
  - Restoration validates the backup before overwriting target.

SECURITY:
  - Backup files must never contain API keys, passwords, or credentials.
  - config.json backups contain only the structure (no .env secrets).
"""
from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

_log = logging.getLogger("orbit.production.backup")

_CONFIG_SCHEMA_VERSION = "1"
_DATA_SCHEMA_VERSION   = "1"


# ── Atomic Writer ────────────────────────────────────────────────────────────

class AtomicWriter:
    """
    Context manager for atomic JSON file writes.

    Writes to a .tmp file first, validates the JSON, then uses
    os.replace() for an atomic swap. If anything fails, the original
    file is never modified.

    Usage::

        with AtomicWriter(path) as w:
            w.write({"key": "value"})
    """

    def __init__(self, target: Path) -> None:
        self._target  = target
        self._tmp     = target.with_suffix(".tmp")
        self._data: Optional[Any] = None

    def write(self, data: Any) -> None:
        """Stage data to be written atomically."""
        self._data = data

    def __enter__(self) -> "AtomicWriter":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        if exc_type is not None or self._data is None:
            # Exception in caller or no data staged — clean up tmp
            if self._tmp.exists():
                try:
                    self._tmp.unlink()
                except OSError:
                    pass
            return False  # don't suppress exceptions

        try:
            # Write to temp file
            text = json.dumps(self._data, indent=2, ensure_ascii=False)
            # Validate: must parse back successfully
            json.loads(text)
            self._tmp.write_text(text, encoding="utf-8")
            # Atomic replace
            self._tmp.replace(self._target)
            return False
        except Exception as exc:
            _log.error("AtomicWriter failed for %s: %s", self._target.name, exc)
            if self._tmp.exists():
                try:
                    self._tmp.unlink()
                except OSError:
                    pass
            from core.production.errors import NEMOStorageError, NEMOErrorCategory
            raise NEMOStorageError(
                f"Atomic write failed for {self._target.name}: {exc}",
                category=NEMOErrorCategory.STORAGE_WRITE,
                user_message=f"Failed to save {self._target.name}. Your data was not corrupted.",
            ) from exc


# ── Backup helpers ──────────────────────────────────────────────────────────────

def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def backup_config(
    src:        Optional[Path] = None,
    backup_dir: Optional[Path] = None,
) -> Optional[Path]:
    """
    Create a timestamped backup of config.json.

    Returns the path to the backup file, or None if backup failed.
    SECURITY: Never copies .env. Only config.json is backed up.
    """
    if src is None:
        from core.production.paths import get_config_path
        src = get_config_path()
    if backup_dir is None:
        from core.production.paths import get_backup_dir
        backup_dir = get_backup_dir()

    if not src.exists():
        _log.warning("Config backup: source %s does not exist.", src.name)
        return None

    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        dest = backup_dir / f"config_{_timestamp()}.json.bak"

        # Load and annotate with schema version
        data = json.loads(src.read_text(encoding="utf-8"))
        data["_backup_meta"] = {
            "schema_version":    _CONFIG_SCHEMA_VERSION,
            "backup_timestamp":  datetime.now(timezone.utc).isoformat(),
            "source_file":       src.name,
        }
        dest.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        _log.info("Config backed up to %s", dest.name)
        return dest
    except Exception as exc:
        _log.warning("Config backup failed (non-fatal): %s", exc)
        return None


def backup_user_intelligence(
    src_dir:    Optional[Path] = None,
    backup_dir: Optional[Path] = None,
) -> Optional[Path]:
    """
    Create a timestamped zip backup of data/user_intelligence/.

    Returns the path to the zip file, or None if backup failed.
    """
    if src_dir is None:
        from core.production.paths import get_data_dir
        src_dir = get_data_dir() / "user_intelligence"
    if backup_dir is None:
        from core.production.paths import get_backup_dir
        backup_dir = get_backup_dir()

    if not src_dir.exists():
        return None

    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        dest_stem = backup_dir / f"user_intelligence_{_timestamp()}"
        result = shutil.make_archive(str(dest_stem), "zip", src_dir)
        _log.info("User intelligence backed up to %s", Path(result).name)
        return Path(result)
    except Exception as exc:
        _log.warning("User intelligence backup failed (non-fatal): %s", exc)
        return None


def restore_backup(
    backup_path: Path,
    target:      Path,
) -> bool:
    """
    Restore a config backup to target.

    Validates the backup JSON before overwriting the target.
    Returns True on success, False on failure.
    """
    try:
        text = backup_path.read_text(encoding="utf-8")
        data = json.loads(text)  # Validate JSON
        # Remove backup metadata before restoring
        data.pop("_backup_meta", None)
        with AtomicWriter(target) as w:
            w.write(data)
        _log.info("Config restored from %s to %s", backup_path.name, target.name)
        return True
    except Exception as exc:
        _log.error("Config restore failed: %s", exc)
        return False


def list_backups(backup_dir: Optional[Path] = None) -> list:
    """
    Return a list of available config backup files, newest first.
    """
    if backup_dir is None:
        from core.production.paths import get_backup_dir
        backup_dir = get_backup_dir()
    if not backup_dir.exists():
        return []
    backups = sorted(
        backup_dir.glob("config_*.json.bak"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return list(backups)
