"""
core/user_intelligence/storage.py
===================================
UserIntelligenceStorage — atomic local JSON persistence.

Design rules
------------
* Atomic writes: write to .tmp file, then rename.
* Versioned: includes schema_version field.
* Corruption recovery: if JSON parse fails, rename corrupt file and start fresh.
* File locking via threading.Lock for concurrent writes.
* No cloud. No network. No telemetry.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Dict, Optional

__all__ = ["UserIntelligenceStorage"]

_log = logging.getLogger("orbit.user_intelligence.storage")

SCHEMA_VERSION = 1
_DEFAULT_STORAGE_PATH = Path("data") / "user_intelligence"
_PROFILE_FILENAME     = "profile.json"


class UserIntelligenceStorage:
    """
    Atomic, versioned, corruption-safe JSON storage for user intelligence data.

    Features
    --------
    * Atomic writes: data goes to .tmp, then os.replace() renames it.
    * Versioned: schema_version field enables future migrations.
    * Corruption recovery: corrupt JSON is renamed to .corrupt and a fresh
      empty profile is returned.
    * Thread-safe: single threading.Lock guards all reads and writes.
    * reset() wipes the storage and starts fresh.
    * backup() copies current state to profile.json.bak.
    """

    def __init__(self, storage_path: Optional[str] = None) -> None:
        if storage_path:
            self._dir = Path(storage_path)
        else:
            self._dir = _DEFAULT_STORAGE_PATH
        self._file   = self._dir / _PROFILE_FILENAME
        self._tmp    = self._dir / ("profile.json" + ".tmp")
        self._lock   = threading.Lock()

    # ── Public API ─────────────────────────────────────────────────────────────

    def load(self) -> Dict[str, Any]:
        """
        Load the stored profile. Returns an empty dict on first run.
        Renames corrupt files to .corrupt and returns empty dict.
        """
        with self._lock:
            return self._load_internal()

    def save(self, data: Dict[str, Any]) -> bool:
        """
        Atomically save data to disk.
        Returns True on success, False on failure.
        """
        with self._lock:
            return self._save_internal(data)

    def backup(self) -> bool:
        """Copy current profile to profile.json.bak."""
        with self._lock:
            if not self._file.exists():
                return False
            try:
                bak = self._file.parent / (self._file.name + ".bak")
                shutil.copy2(self._file, bak)
                return True
            except Exception as exc:
                _log.warning("[UI_STORAGE] Backup failed: %s", exc)
                return False

    def reset(self) -> None:
        """Delete all stored intelligence data."""
        with self._lock:
            for f in [self._file, self._tmp]:
                try:
                    if f.exists():
                        f.unlink()
                except Exception as exc:
                    _log.warning("[UI_STORAGE] Reset failed for %s: %s", f, exc)

    def exists(self) -> bool:
        """Return True if a saved profile file exists."""
        return self._file.exists()

    # ── Internal ────────────────────────────────────────────────────────────────

    def _ensure_dir(self) -> None:
        """Create storage directory if it does not exist."""
        self._dir.mkdir(parents=True, exist_ok=True)

    def _load_internal(self) -> Dict[str, Any]:
        if not self._file.exists():
            return {"schema_version": SCHEMA_VERSION}
        try:
            text = self._file.read_text(encoding="utf-8")
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError("Root must be a dict")
            return data
        except Exception as exc:
            _log.warning("[UI_STORAGE] Corrupt profile (%s) — starting fresh.", exc)
            self._quarantine()
            return {"schema_version": SCHEMA_VERSION}

    def _save_internal(self, data: Dict[str, Any]) -> bool:
        try:
            self._ensure_dir()
            data["schema_version"] = SCHEMA_VERSION
            text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
            self._tmp.write_text(text, encoding="utf-8")
            os.replace(str(self._tmp), str(self._file))
            return True
        except Exception as exc:
            _log.error("[UI_STORAGE] Save failed: %s", exc)
            return False

    def _quarantine(self) -> None:
        """Rename corrupt profile to .corrupt so it is not re-read."""
        try:
            corrupt = self._file.with_suffix(".corrupt")
            shutil.move(str(self._file), str(corrupt))
        except Exception as exc:
            _log.warning("[UI_STORAGE] Could not quarantine corrupt file: %s", exc)
