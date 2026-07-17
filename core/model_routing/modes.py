"""
ORBIT — core/model_routing/modes.py
=====================================
RoutingMode enum — MANUAL or AUTO.
"""
from __future__ import annotations

from enum import Enum


class RoutingMode(str, Enum):
    """
    Controls whether model routing is used by LLMEngine.

    MANUAL (default)
        Existing behavior: LLMEngine uses the provider configured in
        config.json (default_llm = "gemini"). No capability-based routing.

    AUTO
        LLMEngine.ask_for_capability() / chat_for_capability() route
        requests through ModelRouter to select the best available model
        for the required capability.
    """
    MANUAL = "manual"
    AUTO   = "auto"

    def __str__(self) -> str:
        return self.value
