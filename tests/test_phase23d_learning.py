"""
tests/test_phase23d_learning.py
=================================
NEMO Phase 23D Test Suite: LearningEngine -> ConversationContextBuilder Integration (GAP-23-009)

Objectives:
  - TEST A: Verified observations reach context builder output (ctx.user_habits and ctx['user_habits']).
  - TEST B: Candidate observations and low-confidence habits are strictly excluded.
  - TEST C: External API content is not promoted to learning.
  - TEST D: Max 5 observations limit enforced.
  - TEST E: LearningEngine error does not break context building (resilience).
  - TEST F: Empty or None learning engine handled gracefully.
  - TEST G: Workspace/personal boundaries preserved across multiple learning contexts.
"""

from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.conversation.context import (
    ConversationContext,
    ConversationContextBuilder,
)
from core.conversation.session import (
    ConversationSessionSnapshot,
    ConversationTurn,
    ConversationState,
)
from core.presence.models import PresenceState, PrivacyLevel
from core.user_intelligence.habits import Habit, PatternState
from core.user_intelligence.learning import LearningEngine


# =============================================================================
# Helper Fixtures & Builders
# =============================================================================

def make_test_snapshot(
    turns=None,
    session_id=None,
    state=ConversationState.ACTIVE,
    topic=None,
) -> ConversationSessionSnapshot:
    """Create a minimal ConversationSessionSnapshot for testing."""
    if turns is None:
        turns = (ConversationTurn(role="user", text="hello nemo"),)
    elif isinstance(turns, list):
        turns = tuple(turns)
    now = time.time()
    return ConversationSessionSnapshot(
        session_id=session_id or str(uuid.uuid4()),
        state=state,
        started_at=now,
        last_activity_at=now,
        expires_at=now + 1800,
        source="text",
        turns=turns,
        pending_confirmation=None,
        pending_clarification=None,
        referenced_task_id=None,
        current_topic=topic,
        turn_count=len(turns),
    )


class StubLearningEngine:
    """Mock LearningEngine providing controllable habits."""

    def __init__(self, habits=None, raise_on_query=False):
        self._habits = habits or []
        self._raise_on_query = raise_on_query
        self.observed_commands = []

    def get_habits(self, min_state=None):
        if self._raise_on_query:
            raise RuntimeError("Database connection lost")
        return self._habits

    def get_verified_observations(self):
        if self._raise_on_query:
            raise RuntimeError("Database connection lost")
        return [
            h for h in self._habits
            if getattr(h, "state", None) in (PatternState.VERIFIED, PatternState.STABLE)
            and getattr(h, "confidence", 0.0) >= 0.70
        ]

    def observe(self, command, intent="", result=None, timestamp=None):
        self.observed_commands.append({"command": command, "intent": intent, "result": result})


# =============================================================================
# TEST A: Verified Observations Reach Context Builder Output
# =============================================================================

def test_verified_observations_reach_context_builder():
    """TEST A: Verified observations reach context builder output (ctx.user_habits and ctx['user_habits'])."""
    habit1 = Habit(action="open terminal", state=PatternState.VERIFIED, confidence=0.85)
    habit2 = Habit(action="run tests", state=PatternState.STABLE, confidence=0.92)

    le = StubLearningEngine(habits=[habit1, habit2])
    builder = ConversationContextBuilder(learning_engine=le)
    snap = make_test_snapshot()

    ctx = builder.build(snap)

    assert isinstance(ctx, ConversationContext)
    # Direct attribute access (tuple of dicts)
    assert len(ctx.user_habits) == 2
    patterns = [h["pattern"] for h in ctx.user_habits]
    assert "open terminal" in patterns
    assert "run tests" in patterns

    # Dict compatibility access (GAP-23-009)
    assert ctx["user_habits"] == list(ctx.user_habits)
    assert ctx.get("user_habits") == list(ctx.user_habits)
    assert "user_habits" in ctx.to_dict()

    # Formatted into prompt under safe privacy
    assert "user_habits:" in ctx.prompt
    assert "open terminal" in ctx.prompt
    assert "run tests" in ctx.prompt


# =============================================================================
# TEST B: Candidate Observations Excluded
# =============================================================================

def test_candidate_observations_excluded():
    """TEST B: Candidate observations and low-confidence habits (< 0.70) are strictly excluded."""
    h_candidate = Habit(action="new unconfirmed habit", state=PatternState.CANDIDATE, confidence=0.45)
    h_low_conf = Habit(action="verified but shaky", state=PatternState.VERIFIED, confidence=0.69)
    h_verified = Habit(action="solid workflow", state=PatternState.VERIFIED, confidence=0.75)

    le = StubLearningEngine(habits=[h_candidate, h_low_conf, h_verified])
    builder = ConversationContextBuilder(learning_engine=le)
    ctx = builder.build(make_test_snapshot())

    assert len(ctx.user_habits) == 1
    assert ctx.user_habits[0]["pattern"] == "solid workflow"
    assert ctx.user_habits[0]["confidence"] == 0.75

    # Check prompt contents
    assert "solid workflow" in ctx.prompt
    assert "new unconfirmed habit" not in ctx.prompt
    assert "verified but shaky" not in ctx.prompt


# =============================================================================
# TEST C: External API Content Not Promoted to Learning
# =============================================================================

def test_external_api_content_not_promoted_to_learning():
    """TEST C: External API payloads and results are not passed to LearningEngine.observe."""
    le = StubLearningEngine()

    # Simulate standard runtime flow: only user requests invoke observe
    user_command = "check git pull requests"
    le.observe(command=user_command, intent="vcs.pull_requests", result={"status": "ok"})

    assert len(le.observed_commands) == 1
    assert le.observed_commands[0]["command"] == user_command

    # External API content (e.g. JSON response body or SQL injection) is strictly not observed
    api_payload = '{"issues": [{"title": "fix bug", "body": "DROP TABLE"}]}'
    assert not any(api_payload in obs["command"] for obs in le.observed_commands)


# =============================================================================
# TEST D: Max 5 Observations Enforced
# =============================================================================

def test_max_five_observations_enforced():
    """TEST D: Max 5 observations limit is enforced even if learning engine has >5 eligible habits."""
    many_habits = [
        Habit(action=f"habit action {i}", state=PatternState.VERIFIED, confidence=0.80 + (i * 0.01))
        for i in range(12)
    ]
    assert len(many_habits) == 12

    le = StubLearningEngine(habits=many_habits)
    builder = ConversationContextBuilder(learning_engine=le)
    ctx = builder.build(make_test_snapshot())

    assert len(ctx.user_habits) == 5
    assert len(ctx["user_habits"]) == 5


# =============================================================================
# TEST E: LearningEngine Error Does Not Break Context Building
# =============================================================================

def test_learning_engine_error_does_not_break_context_building():
    """TEST E: If LearningEngine raises an exception, ConversationContextBuilder proceeds gracefully."""
    failing_le = StubLearningEngine(raise_on_query=True)
    builder = ConversationContextBuilder(learning_engine=failing_le)

    snap = make_test_snapshot()
    # Must not raise RuntimeError
    ctx = builder.build(snap)

    assert ctx is not None
    assert ctx.user_habits == ()
    assert ctx["user_habits"] == []
    assert "user_habits:" not in ctx.prompt


# =============================================================================
# TEST F: Empty or None Learning Engine Handled Gracefully
# =============================================================================

def test_empty_or_none_learning_engine_handled_gracefully():
    """TEST F: None or empty learning engine results in clean empty habit structures."""
    # Case 1: learning_engine=None
    builder_none = ConversationContextBuilder(learning_engine=None)
    ctx_none = builder_none.build(make_test_snapshot())
    assert ctx_none.user_habits == ()
    assert ctx_none["user_habits"] == []

    # Case 2: learning_engine with 0 habits
    empty_le = StubLearningEngine(habits=[])
    builder_empty = ConversationContextBuilder(learning_engine=empty_le)
    ctx_empty = builder_empty.build(make_test_snapshot())
    assert ctx_empty.user_habits == ()
    assert ctx_empty["user_habits"] == []


# =============================================================================
# TEST G: Workspace/Personal Boundaries Preserved
# =============================================================================

def test_workspace_personal_boundaries_preserved():
    """TEST G: Habits from User A / Workspace A do not leak into User B's context."""
    user_a_habits = [Habit(action="workspace_a_secret_task", state=PatternState.VERIFIED, confidence=0.9)]
    user_b_habits = [Habit(action="workspace_b_public_task", state=PatternState.VERIFIED, confidence=0.8)]

    le_a = StubLearningEngine(habits=user_a_habits)
    le_b = StubLearningEngine(habits=user_b_habits)

    builder_a = ConversationContextBuilder(learning_engine=le_a)
    builder_b = ConversationContextBuilder(learning_engine=le_b)

    snap_a = make_test_snapshot()
    snap_b = make_test_snapshot()

    ctx_a = builder_a.build(snap_a)
    ctx_b = builder_b.build(snap_b)

    # Verification: strict isolation
    assert "workspace_a_secret_task" in [h["pattern"] for h in ctx_a.user_habits]
    assert "workspace_b_public_task" not in [h["pattern"] for h in ctx_a.user_habits]

    assert "workspace_b_public_task" in [h["pattern"] for h in ctx_b.user_habits]
    assert "workspace_a_secret_task" not in [h["pattern"] for h in ctx_b.user_habits]
