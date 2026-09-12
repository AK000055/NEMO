
"""
core/presence/activity_models.py
=================================
NEMO Phase 21B -- Activity & Context Intelligence

Canonical activity data models.

Import-safe: zero side effects, no I/O.
"""
from __future__ import annotations

import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from threading import Lock
from typing import Deque, Dict, FrozenSet, List, Optional, Tuple


# ─────────────────────────────────────────────────────────────────────────────
# ActivityType  (extensible str enum)
# ─────────────────────────────────────────────────────────────────────────────

class ActivityType(str, Enum):
    """
    Canonical user activity categories inferred by Phase 21B.

    Design notes:
    - Values are stable string identifiers so future phases can extend without
      breaking serialised state.
    - UNKNOWN is the safe default when evidence is insufficient.
    - OTHER covers valid activity not covered by existing categories.
    """
    UNKNOWN              = "UNKNOWN"
    GENERAL_DESKTOP      = "GENERAL_DESKTOP"
    CODING               = "CODING"
    DEBUGGING            = "DEBUGGING"
    WRITING              = "WRITING"
    DOCUMENT_EDITING     = "DOCUMENT_EDITING"
    PRESENTATION         = "PRESENTATION"
    SPREADSHEET_WORK     = "SPREADSHEET_WORK"
    RESEARCH             = "RESEARCH"
    BROWSING             = "BROWSING"
    COMMUNICATION        = "COMMUNICATION"
    MEDIA_CONSUMPTION    = "MEDIA_CONSUMPTION"
    FILE_MANAGEMENT      = "FILE_MANAGEMENT"
    SYSTEM_CONFIGURATION = "SYSTEM_CONFIGURATION"
    DEVELOPMENT          = "DEVELOPMENT"
    OTHER                = "OTHER"

    def __str__(self) -> str:
        return self.value

    @classmethod
    def safe_parse(cls, value: str) -> "ActivityType":
        """Parse a string to ActivityType, returning UNKNOWN on failure."""
        try:
            return cls(value)
        except (ValueError, KeyError):
            return cls.UNKNOWN

    def is_productive(self) -> bool:
        """Heuristic: is this a typically productive activity?"""
        return self in {
            ActivityType.CODING, ActivityType.DEBUGGING, ActivityType.WRITING,
            ActivityType.DOCUMENT_EDITING, ActivityType.PRESENTATION,
            ActivityType.SPREADSHEET_WORK, ActivityType.RESEARCH,
            ActivityType.DEVELOPMENT,
        }


# ─────────────────────────────────────────────────────────────────────────────
# ActivitySignalType  (string constants for signal provenance)
# ─────────────────────────────────────────────────────────────────────────────

class ActivitySignalType:
    """Canonical signal-source identifiers used in ActivityHypothesis.source_signals."""
    APPLICATION   = "application"
    WINDOW_TITLE  = "window_title"
    DURATION      = "duration"
    TRANSITION    = "transition"
    IDLE_STATE    = "idle_state"
    TEMPORAL      = "temporal"
    USER_INTEL    = "user_intelligence"

    ALL: FrozenSet[str] = frozenset({
        "application", "window_title", "duration",
        "transition", "idle_state", "temporal", "user_intelligence",
    })


# ─────────────────────────────────────────────────────────────────────────────
# ActivityHypothesis  (immutable result of inference)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ActivityHypothesis:
    """
    The result of multi-signal, probabilistic activity inference.

    Frozen (immutable) by design — inference produces new instances rather
    than mutating state.

    Semantic contract
    -----------------
    An ActivityHypothesis represents the *most probable* activity inferred
    from available signals at a point in time.  It is NOT a factual claim
    about user intent.

    - ``activity_type`` is the inferred category, not a proven fact.
    - ``confidence`` is a probabilistic estimate, not a certainty measure.
      It is capped at MAX_CONFIDENCE (0.95); the system never claims certainty.
    - ``evidence`` lists the *supporting signals* that raised this hypothesis.
      Signals (e.g. a ``.py`` extension visible in the title) increase the
      *probability* of a CODING inference but do not constitute proof that the
      user is actively writing code.
    - ``stability`` grows the longer the inferred type stays the same;
      it does not imply the inference has become more factually true.

    Consumers of this object should treat it as advisory data only.  No
    autonomous action may be triggered solely by reading a hypothesis.

    Fields
    ------
    activity_type     : The inferred (most-probable) activity category.
    confidence        : Probabilistic estimate in [0.0, MAX_CONFIDENCE].
                        0.0 = insufficient evidence / OFF mode.
    evidence          : Human-readable list of supporting signal descriptions.
                        Privacy-safe only.  Does not imply certainty.
    started_at        : Monotonic timestamp when this activity type was first
                        inferred in the current session.
    last_updated_at   : Monotonic timestamp of most recent evidence update.
    duration_s        : Seconds since started_at.
    application       : Active application when hypothesis was produced.
    window_title      : Privacy-filtered window title (BLOCKED → empty str).
    stability         : 0.0 (just changed) … 1.0 (long-held hypothesis).
    source_signals    : Which signal types contributed (ActivitySignalType.*).
    hypothesis_id     : Unique identifier for this hypothesis instance.
    """
    activity_type  : ActivityType       = ActivityType.UNKNOWN
    confidence     : float              = 0.0
    evidence       : Tuple[str, ...]    = field(default_factory=tuple)
    started_at     : float              = field(default_factory=time.monotonic)
    last_updated_at: float              = field(default_factory=time.monotonic)
    duration_s     : float              = 0.0
    application    : str                = ""
    window_title   : str                = ""
    stability      : float              = 0.0
    source_signals : Tuple[str, ...]    = field(default_factory=tuple)
    hypothesis_id  : str                = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def __post_init__(self):
        # Validate ranges
        object.__setattr__(self, "confidence", max(0.0, min(1.0, self.confidence)))
        object.__setattr__(self, "stability",  max(0.0, min(1.0, self.stability)))
        # Ensure immutable sequence types
        if isinstance(self.evidence, list):
            object.__setattr__(self, "evidence", tuple(self.evidence))
        if isinstance(self.source_signals, list):
            object.__setattr__(self, "source_signals", tuple(self.source_signals))

    def to_dict(self) -> Dict:
        return {
            "activity_type":   str(self.activity_type),
            "confidence":      round(self.confidence, 3),
            "evidence":        list(self.evidence),
            "started_at":      self.started_at,
            "last_updated_at": self.last_updated_at,
            "duration_s":      round(self.duration_s, 1),
            "application":     self.application,
            "window_title":    self.window_title,
            "stability":       round(self.stability, 3),
            "source_signals":  list(self.source_signals),
            "hypothesis_id":   self.hypothesis_id,
        }

    def with_updates(self, **kwargs) -> "ActivityHypothesis":
        """Return a new hypothesis with selected fields updated."""
        fields = self.to_dict()
        fields.update(kwargs)
        return ActivityHypothesis(
            activity_type   = ActivityType.safe_parse(fields["activity_type"]),
            confidence      = fields["confidence"],
            evidence        = tuple(fields["evidence"]),
            started_at      = fields.get("started_at", self.started_at),
            last_updated_at = fields.get("last_updated_at", time.monotonic()),
            duration_s      = fields.get("duration_s", self.duration_s),
            application     = fields["application"],
            window_title    = fields["window_title"],
            stability       = fields["stability"],
            source_signals  = tuple(fields["source_signals"]),
        )

    def __repr__(self) -> str:
        return (f"ActivityHypothesis({self.activity_type}, "
                f"conf={self.confidence:.2f}, stab={self.stability:.2f})")


# ─────────────────────────────────────────────────────────────────────────────
# ActivityTransition
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ActivityTransition:
    """A meaningful change in the inferred activity type."""
    previous    : ActivityType
    current     : ActivityType
    confidence  : float
    timestamp   : float = field(default_factory=time.time)
    application : str   = ""

    def to_dict(self) -> Dict:
        return {
            "previous":    str(self.previous),
            "current":     str(self.current),
            "confidence":  round(self.confidence, 3),
            "timestamp":   self.timestamp,
            "application": self.application,
        }


# ─────────────────────────────────────────────────────────────────────────────
# ActivityHistory  (bounded, thread-safe)
# ─────────────────────────────────────────────────────────────────────────────

class ActivityHistory:
    """
    Bounded ring buffer of ActivityHypothesis records.

    Thread-safe.  Maximum size is enforced.  No unbounded growth.
    """
    DEFAULT_MAXLEN = 50

    def __init__(self, maxlen: int = DEFAULT_MAXLEN):
        self._maxlen = max(5, maxlen)
        self._buf: Deque[ActivityHypothesis] = deque(maxlen=self._maxlen)
        self._transitions: Deque[ActivityTransition] = deque(maxlen=self._maxlen)
        self._lock = Lock()

    def record(self, hypothesis: ActivityHypothesis) -> Optional[ActivityTransition]:
        """
        Record a new hypothesis.
        Returns an ActivityTransition if the activity type changed, else None.
        """
        with self._lock:
            previous = self._buf[-1] if self._buf else None
            self._buf.append(hypothesis)
            if previous and previous.activity_type != hypothesis.activity_type:
                t = ActivityTransition(
                    previous    = previous.activity_type,
                    current     = hypothesis.activity_type,
                    confidence  = hypothesis.confidence,
                    application = hypothesis.application,
                )
                self._transitions.append(t)
                return t
        return None

    def recent(self, n: int = 10) -> List[ActivityHypothesis]:
        with self._lock:
            items = list(self._buf)
        return list(reversed(items[-n:]))

    def recent_transitions(self, n: int = 5) -> List[ActivityTransition]:
        with self._lock:
            items = list(self._transitions)
        return list(reversed(items[-n:]))

    def current(self) -> Optional[ActivityHypothesis]:
        with self._lock:
            return self._buf[-1] if self._buf else None

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()
            self._transitions.clear()

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._buf)

    @property
    def maxlen(self) -> int:
        return self._maxlen
