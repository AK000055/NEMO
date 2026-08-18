"""
NEMO — core/production/paths.py
==================================
Windows-first path management.

All NEMO data paths are resolved here. No machine-specific paths
are hardcoded — all paths are relative to the project root or
resolved via environment variables.

Future Windows AppData migration:
    When NEMO is installed as a proper Windows application, paths
    should resolve to %APPDATA%\\NEMO\\. Until then, all paths remain
    relative to the project root for developer convenience.

NEVER hardcode: C:\\Users\\<username>\\...
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

# ── Root resolution ───────────────────────────────────────────────────────────
# Resolve project root as the directory containing this package.
# This works whether NEMO is run via `python main.py` or `nemo` entry point.
_THIS_FILE   = Path(__file__).resolve()
_PACKAGE_DIR = _THIS_FILE.parent          # core/production/
_CORE_DIR    = _PACKAGE_DIR.parent        # core/
_PROJECT_ROOT: Path = _CORE_DIR.parent   # orbit/ (project root)


def get_project_root() -> Path:
    """Return the absolute path to the NEMO project root."""
    return _PROJECT_ROOT


def get_data_dir() -> Path:
    """
    Return the path to the NEMO data directory.
    Default: <project_root>/data/
    Override: NEMO_DATA_DIR environment variable.
    """
    override = os.environ.get("NEMO_DATA_DIR")
    if override:
        return Path(override).resolve()
    return _PROJECT_ROOT / "data"


def get_log_dir() -> Path:
    """
    Return the path to the NEMO log directory.
    Default: <project_root>/logs/
    Override: NEMO_LOG_DIR environment variable.
    """
    override = os.environ.get("NEMO_LOG_DIR")
    if override:
        return Path(override).resolve()
    return _PROJECT_ROOT / "logs"


def get_cache_dir() -> Path:
    """
    Return the path to the NEMO cache directory.
    Default: <project_root>/cache/
    Override: NEMO_CACHE_DIR environment variable.
    """
    override = os.environ.get("NEMO_CACHE_DIR")
    if override:
        return Path(override).resolve()
    return _PROJECT_ROOT / "cache"


def get_temp_dir() -> Path:
    """
    Return the path to the NEMO temporary files directory.
    Default: <project_root>/temp/
    Override: NEMO_TEMP_DIR environment variable.
    """
    override = os.environ.get("NEMO_TEMP_DIR")
    if override:
        return Path(override).resolve()
    return _PROJECT_ROOT / "temp"


def get_backup_dir() -> Path:
    """
    Return the path to the NEMO backup directory.
    Default: <project_root>/backups/
    Override: NEMO_BACKUP_DIR environment variable.
    """
    override = os.environ.get("NEMO_BACKUP_DIR")
    if override:
        return Path(override).resolve()
    return _PROJECT_ROOT / "backups"


def get_config_path() -> Path:
    """
    Return the path to config.json.
    Default: <project_root>/config.json
    Override: NEMO_CONFIG_PATH environment variable.
    """
    override = os.environ.get("NEMO_CONFIG_PATH")
    if override:
        return Path(override).resolve()
    return _PROJECT_ROOT / "config.json"


def ensure_directories(extra_dirs: Optional[list] = None) -> list:
    """
    Create all required NEMO directories if they do not exist.

    Parameters
    ----------
    extra_dirs:
        Additional Path objects to create.

    Returns
    -------
    list of str
        Names of directories that were newly created.
    """
    required = [
        get_data_dir(),
        get_log_dir(),
        get_cache_dir(),
        get_temp_dir(),
        get_backup_dir(),
        get_data_dir() / "user_intelligence",
    ]
    if extra_dirs:
        required.extend(extra_dirs)

    created = []
    for d in required:
        if not d.exists():
            try:
                d.mkdir(parents=True, exist_ok=True)
                created.append(str(d))
            except OSError:
                pass  # Caller handles failures via health checks
    return created


def safe_relative(path: Path, base: Optional[Path] = None) -> str:
    """
    Return a relative path string safe for display (no machine-specific prefix).
    Falls back to just the filename if relative resolution fails.
    """
    try:
        base = base or _PROJECT_ROOT
        return str(path.relative_to(base))
    except ValueError:
        return path.name


def is_safe_path(path: Path, base: Path) -> bool:
    """
    Return True if `path` is inside `base` (path traversal guard).
    """
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False
