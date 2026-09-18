"""
ORBIT — core/conversation/__init__.py
=======================================
NEMO Phase 21E-A/B/C — Conversation State Foundation + Context & Privacy Gateway
             + ConversationManager Orchestration

Public API for the core.conversation package.

Phase 21E-A: Conversation state primitives (models, session, manager)
Phase 21E-B: Privacy-gated context builder (context)
Phase 21E-C: ConversationManager orchestration, ConversationTurnResult, VoiceAdapter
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
from core.conversation.context import (
    PROMPT_MAX_TURNS,
    PROMPT_MAX_TOKENS,
    ConversationContext,
    ConversationContextBuilder,
)
from core.conversation.turn_result import (
    MAX_RESPONSE_TEXT_LEN,
    ConversationTurnResult,
    ConversationTurnResultError,
)
from core.conversation.manager import ConversationManager
from core.conversation.voice_adapter import VoiceAdapter

__all__ = [
    # Bounds (21E-A)
    "MAX_TURNS",
    "SESSION_TTL_SECONDS",
    "MAX_CONCURRENT_SESSIONS",
    # Bounds (21E-B)
    "PROMPT_MAX_TURNS",
    "PROMPT_MAX_TOKENS",
    # Bounds (21E-C)
    "MAX_RESPONSE_TEXT_LEN",
    # Enums / state
    "ConversationState",
    # Data models (21E-A)
    "ConversationTurn",
    "ConversationSessionSnapshot",
    # Session (21E-A)
    "ConversationSession",
    "ConversationSessionManager",
    # Context (21E-B)
    "ConversationContext",
    "ConversationContextBuilder",
    # Orchestration (21E-C)
    "ConversationTurnResult",
    "ConversationManager",
    "VoiceAdapter",
    # Errors
    "ConversationTurnError",
    "ConversationSessionError",
    "ConversationTurnResultError",
]

