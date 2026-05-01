"""
ORBIT - Helper Utilities
"""

from __future__ import annotations
import json
import os


def load_memory(path: str) -> dict:
    """Load memory from JSON file; return empty dict if not found."""
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except json.JSONDecodeError:
            return {}
    return {}


def save_memory(path: str, data: dict) -> None:
    """Persist memory dict to JSON file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def clamp(value: float, minimum: float, maximum: float) -> float:
    """Clamp a value between minimum and maximum."""
    return max(minimum, min(value, maximum))


def truncate(text: str, max_len: int = 200, suffix: str = "...") -> str:
    """Truncate text to max_len characters."""
    return text if len(text) <= max_len else text[: max_len - len(suffix)] + suffix
