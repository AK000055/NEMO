"""
ORBIT - File Manager Module
Provides safe file and directory operations.
"""

from __future__ import annotations
import os
import shutil
from config import Config


class FileManager:
    def __init__(self, config: Config) -> None:
        self.config = config

    def handle(self, intent: str, raw_input: str) -> str:
        return f"[FileManager] Received: {raw_input!r}. Implement specific file commands here."

    # ── Helpers ───────────────────────────────────────────────────────────────

    def read_file(self, path: str) -> str:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    def write_file(self, path: str, content: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def delete_file(self, path: str) -> None:
        os.remove(path)

    def copy(self, src: str, dst: str) -> None:
        shutil.copy2(src, dst)

    def move(self, src: str, dst: str) -> None:
        shutil.move(src, dst)

    def list_dir(self, path: str = ".") -> list[str]:
        return os.listdir(path)
