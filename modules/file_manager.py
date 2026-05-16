"""
ORBIT — modules/file_manager.py
=================================
Safe file and directory operations for ORBIT.

Methods exposed to TaskAutomationEngine (must match ToolRegistry):
  create_folder(folder_path)            → dict
  delete_file(file_path)                → dict
  move_file(src, dst)                   → dict
  list_directory(path=".")              → dict
  read_file(path)                       → str
  write_file(path, content)             → dict
  copy(src, dst)                        → dict
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Any, Dict

from config import Config

log = logging.getLogger("orbit.file")


# ── Module-level functional API (checked first by TaskAutomationEngine) ────────

def create_folder(folder_path: str) -> Dict[str, Any]:
    """
    Create a new folder at *folder_path* (including all intermediate directories).

    Args:
        folder_path: Absolute or relative path for the new folder.

    Returns:
        ``{"status": "success", "path": resolved_path, "message": ...}``
    """
    if not folder_path or not str(folder_path).strip():
        raise ValueError("folder_path must not be empty.")

    resolved = str(Path(folder_path).resolve())
    os.makedirs(resolved, exist_ok=True)
    log.info("[FILE] create_folder: %s", resolved)
    return {
        "status":  "success",
        "path":    resolved,
        "message": f"Folder created: {resolved}",
    }


def move_file(src: str, dst: str) -> Dict[str, Any]:
    """
    Move or rename a file/folder from *src* to *dst*.

    Args:
        src: Source path.
        dst: Destination path.

    Returns:
        ``{"status": "success", "src": ..., "dst": ..., "message": ...}``
    """
    if not src or not dst:
        raise ValueError("src and dst must not be empty.")
    if not os.path.exists(src):
        raise FileNotFoundError(f"Source not found: {src!r}")

    dst_resolved = str(Path(dst).resolve())
    shutil.move(src, dst_resolved)
    log.info("[FILE] move_file: %s -> %s", src, dst_resolved)
    return {
        "status":  "success",
        "src":     src,
        "dst":     dst_resolved,
        "message": f"Moved '{src}' to '{dst_resolved}'",
    }


def list_directory(path: str = ".") -> Dict[str, Any]:
    """
    List the contents of a directory.

    Args:
        path: Directory path (default: current working directory).

    Returns:
        ``{"status": "success", "path": ..., "entries": [...], "message": ...}``
    """
    resolved = str(Path(path or ".").resolve())
    if not os.path.exists(resolved):
        raise FileNotFoundError(f"Path not found: {resolved!r}")
    if not os.path.isdir(resolved):
        raise NotADirectoryError(f"Not a directory: {resolved!r}")

    entries = sorted(os.listdir(resolved))
    log.info("[FILE] list_directory: %s (%d entries)", resolved, len(entries))
    return {
        "status":  "success",
        "path":    resolved,
        "entries": entries,
        "message": f"{len(entries)} item(s) in '{resolved}'",
    }


def delete_file(file_path: str) -> Dict[str, Any]:
    """Delete a file at *file_path*."""
    if not file_path:
        raise ValueError("file_path must not be empty.")
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path!r}")
    if os.path.isdir(file_path):
        raise IsADirectoryError(f"Path is a directory, not a file: {file_path!r}")

    os.remove(file_path)
    log.info("[FILE] delete_file: %s", file_path)
    return {"status": "success", "path": file_path, "message": f"Deleted '{file_path}'"}


def read_file(path: str) -> str:
    """Read and return the text contents of a file."""
    if not path:
        raise ValueError("path must not be empty.")
    return Path(path).read_text(encoding="utf-8", errors="replace")


def write_file(path: str, content: str) -> Dict[str, Any]:
    """Write *content* to *path* (creates file + parent dirs if needed)."""
    if not path:
        raise ValueError("path must not be empty.")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(content, encoding="utf-8")
    log.info("[FILE] write_file: %s", path)
    return {"status": "success", "path": path, "message": f"Written '{path}'"}


def copy(src: str, dst: str) -> Dict[str, Any]:
    """Copy *src* to *dst*."""
    if not src or not dst:
        raise ValueError("src and dst must not be empty.")
    if not os.path.exists(src):
        raise FileNotFoundError(f"Source not found: {src!r}")
    shutil.copy2(src, dst)
    log.info("[FILE] copy: %s -> %s", src, dst)
    return {"status": "success", "src": src, "dst": dst, "message": f"Copied '{src}' to '{dst}'"}


# ──────────────────────────────────────────────────────────────────────────────
# FileManager class (thin wrapper around module-level functions above)
# ──────────────────────────────────────────────────────────────────────────────

class FileManager:
    """
    Class-based wrapper over the module-level file functions.

    TaskAutomationEngine._call_file() tries the module-level functions first
    (faster, no instance needed).  This class is a fallback and is also useful
    for direct instantiation in tests.
    """

    def __init__(self, config: Config) -> None:
        self.config = config

    def handle(self, intent: str, raw_input: str) -> str:
        return f"[FileManager] Received: {raw_input!r}. Use structured workflow steps."

    # Delegate every method to the module-level functions
    def create_folder(self, folder_path: str)      -> Dict[str, Any]: return create_folder(folder_path)
    def delete_file(self, file_path: str)           -> Dict[str, Any]: return delete_file(file_path)
    def move_file(self, src: str, dst: str)         -> Dict[str, Any]: return move_file(src, dst)
    def list_directory(self, path: str = ".")       -> Dict[str, Any]: return list_directory(path)
    def read_file(self, path: str)                  -> str:            return read_file(path)
    def write_file(self, path: str, content: str)   -> Dict[str, Any]: return write_file(path, content)
    def copy(self, src: str, dst: str)              -> Dict[str, Any]: return copy(src, dst)

    # Backward-compat aliases (old names used in tests)
    def move(self, src: str, dst: str)     -> Dict[str, Any]: return move_file(src, dst)
    def list_dir(self, path: str = ".")    -> Dict[str, Any]: return list_directory(path)
