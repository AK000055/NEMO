"""
ORBIT — core/conversation/__init__.py
=======================================
NEMO Phase 21E-A — Conversation State Foundation

Public API for the core.conversation package (Phase 21E-A only).

Only conversation state primitives are exported here.
LLM integration, ModelRouter, VoiceEngine, AgentController,
and all execution components are NOT part of Phase 21E-A.
"""
from __future__ import annotations

from core.conversation.models import (
    MAX_TURNS,
    SESSION_TTL_SECONDS,
    ConversationState,
    ConversationTurn,
    ConversationTurnError,
    ConversationSessionSnapshot,
)
from core.conversation.session import (
    MAX_CONCURRENT_SESSIONS,
    ConversationSession,
    ConversationSessionError,
    ConversationSessionManager,
)

__all__ = [
    # Bounds
    "MAX_TURNS",
    "SESSION_TTL_SECONDS",
    "MAX_CONCURRENT_SESSIONS",
    # Enums / state
    "ConversationState",
    # Data models
    "ConversationTurn",
    "ConversationSessionSnapshot",
    # Session
    "ConversationSession",
    "ConversationSessionManager",
    # Errors
    "ConversationTurnError",
    "ConversationSessionError",
]
