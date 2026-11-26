"""
ORBIT - Permission Engine
Enforces action-level permissions based on the configured level.
"""

from __future__ import annotations
from config import Config

# Map permission levels to allowed intent prefixes
PERMISSION_MAP: dict[str, set[str]] = {
    "low":    {"ai"},
    "medium": {"ai", "file"},
    "high":   {"ai", "file", "system", "automation", "coding"},
}


class PermissionEngine:
    def __init__(self, config: Config) -> None:
        self.level = config.PERMISSION_LEVEL
        self.allowed = PERMISSION_MAP.get(self.level, set())

    def is_allowed(self, intent: str) -> bool:
        prefix = intent.split(":")[0] if ":" in intent else intent
        return prefix in self.allowed
