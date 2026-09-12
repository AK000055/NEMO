
"""
core/presence/activity_signals.py
===================================
NEMO Phase 21B -- Activity Signal Extraction

Deterministic, local signal extraction from application/window context.
No LLM calls. No cloud calls. No execution.

Each signal returns a list of (ActivityType, weight, evidence_str) tuples.
The ActivityUnderstanding engine aggregates these into a final hypothesis.

Semantic note on evidence strings
----------------------------------
Evidence strings (e.g. "Python file likely open") describe *supporting signals*,
not ground truth.  A ``.py`` extension visible in the window title increases the
probability of a CODING inference but does not prove that the user is actively
writing code.  Consumers should treat evidence as signal descriptions, not facts.
"""
from __future__ import annotations

import re
import time
from typing import Dict, List, Optional, Tuple

from core.presence.activity_models import ActivityType, ActivitySignalType

# Type alias: list of (activity_type, weight, evidence)
SignalResult = List[Tuple[ActivityType, float, str]]

# ─────────────────────────────────────────────────────────────────────────────
# Application signal table
# ─────────────────────────────────────────────────────────────────────────────

# Map app-name substrings (lower) -> list of (ActivityType, base_weight)
# Multiple entries per app allow for ambiguity (VS Code could be CODING or DEBUGGING)
_APP_SIGNAL_TABLE: List[Tuple[str, List[Tuple[ActivityType, float]]]] = [
    # IDEs / code editors
    ("visual studio code",  [(ActivityType.CODING, 0.60), (ActivityType.DEVELOPMENT, 0.20)]),
    ("vscode",              [(ActivityType.CODING, 0.60), (ActivityType.DEVELOPMENT, 0.20)]),
    ("pycharm",             [(ActivityType.CODING, 0.65), (ActivityType.DEBUGGING, 0.15)]),
    ("intellij",            [(ActivityType.CODING, 0.65), (ActivityType.DEBUGGING, 0.15)]),
    ("eclipse",             [(ActivityType.CODING, 0.60), (ActivityType.DEBUGGING, 0.15)]),
    ("android studio",      [(ActivityType.CODING, 0.60), (ActivityType.DEBUGGING, 0.20)]),
    ("xcode",               [(ActivityType.CODING, 0.60), (ActivityType.DEBUGGING, 0.20)]),
    ("vim",                 [(ActivityType.CODING, 0.55), (ActivityType.WRITING, 0.15)]),
    ("neovim",              [(ActivityType.CODING, 0.55), (ActivityType.WRITING, 0.15)]),
    ("emacs",               [(ActivityType.CODING, 0.50), (ActivityType.WRITING, 0.20)]),
    ("sublime text",        [(ActivityType.CODING, 0.50), (ActivityType.WRITING, 0.20)]),
    ("atom",                [(ActivityType.CODING, 0.50)]),
    ("notepad++",           [(ActivityType.CODING, 0.35), (ActivityType.WRITING, 0.30)]),
    # Terminal / shell
    ("powershell",          [(ActivityType.DEVELOPMENT, 0.50), (ActivityType.SYSTEM_CONFIGURATION, 0.25)]),
    ("terminal",            [(ActivityType.DEVELOPMENT, 0.45), (ActivityType.DEBUGGING, 0.20)]),
    ("command prompt",      [(ActivityType.DEVELOPMENT, 0.40), (ActivityType.SYSTEM_CONFIGURATION, 0.25)]),
    ("git bash",            [(ActivityType.DEVELOPMENT, 0.50), (ActivityType.CODING, 0.25)]),
    ("windows terminal",    [(ActivityType.DEVELOPMENT, 0.50), (ActivityType.SYSTEM_CONFIGURATION, 0.20)]),
    ("wsl",                 [(ActivityType.DEVELOPMENT, 0.55), (ActivityType.CODING, 0.20)]),
    # Productivity / office
    ("microsoft word",      [(ActivityType.DOCUMENT_EDITING, 0.70), (ActivityType.WRITING, 0.20)]),
    ("word",                [(ActivityType.DOCUMENT_EDITING, 0.60), (ActivityType.WRITING, 0.20)]),
    ("microsoft excel",     [(ActivityType.SPREADSHEET_WORK, 0.75)]),
    ("excel",               [(ActivityType.SPREADSHEET_WORK, 0.70)]),
    ("google sheets",       [(ActivityType.SPREADSHEET_WORK, 0.70)]),
    ("microsoft powerpoint",[(ActivityType.PRESENTATION, 0.75)]),
    ("powerpoint",          [(ActivityType.PRESENTATION, 0.70)]),
    ("google slides",       [(ActivityType.PRESENTATION, 0.65)]),
    ("keynote",             [(ActivityType.PRESENTATION, 0.65)]),
    ("libreoffice",         [(ActivityType.DOCUMENT_EDITING, 0.50), (ActivityType.SPREADSHEET_WORK, 0.20)]),
    ("notion",              [(ActivityType.WRITING, 0.45), (ActivityType.RESEARCH, 0.25)]),
    ("obsidian",            [(ActivityType.WRITING, 0.50), (ActivityType.RESEARCH, 0.25)]),
    ("onenote",             [(ActivityType.WRITING, 0.45), (ActivityType.RESEARCH, 0.20)]),
    ("evernote",            [(ActivityType.WRITING, 0.40), (ActivityType.RESEARCH, 0.25)]),
    # Communication
    ("microsoft teams",     [(ActivityType.COMMUNICATION, 0.70)]),
    ("slack",               [(ActivityType.COMMUNICATION, 0.70)]),
    ("discord",             [(ActivityType.COMMUNICATION, 0.55), (ActivityType.MEDIA_CONSUMPTION, 0.15)]),
    ("zoom",                [(ActivityType.COMMUNICATION, 0.75)]),
    ("skype",               [(ActivityType.COMMUNICATION, 0.70)]),
    ("outlook",             [(ActivityType.COMMUNICATION, 0.65)]),
    ("thunderbird",         [(ActivityType.COMMUNICATION, 0.60)]),
    # Browser
    ("google chrome",       [(ActivityType.BROWSING, 0.45), (ActivityType.RESEARCH, 0.25)]),
    ("mozilla firefox",     [(ActivityType.BROWSING, 0.45), (ActivityType.RESEARCH, 0.25)]),
    ("microsoft edge",      [(ActivityType.BROWSING, 0.45), (ActivityType.RESEARCH, 0.25)]),
    ("opera",               [(ActivityType.BROWSING, 0.45), (ActivityType.RESEARCH, 0.20)]),
    ("safari",              [(ActivityType.BROWSING, 0.45), (ActivityType.RESEARCH, 0.20)]),
    # Media
    ("spotify",             [(ActivityType.MEDIA_CONSUMPTION, 0.55)]),
    ("vlc",                 [(ActivityType.MEDIA_CONSUMPTION, 0.65)]),
    ("windows media player",[(ActivityType.MEDIA_CONSUMPTION, 0.65)]),
    ("netflix",             [(ActivityType.MEDIA_CONSUMPTION, 0.70)]),
    ("youtube music",       [(ActivityType.MEDIA_CONSUMPTION, 0.60)]),
    # File management
    ("file explorer",       [(ActivityType.FILE_MANAGEMENT, 0.65)]),
    ("windows explorer",    [(ActivityType.FILE_MANAGEMENT, 0.65)]),
    ("7-zip",               [(ActivityType.FILE_MANAGEMENT, 0.60)]),
    ("winrar",              [(ActivityType.FILE_MANAGEMENT, 0.55)]),
    # System config
    ("task manager",        [(ActivityType.SYSTEM_CONFIGURATION, 0.60)]),
    ("control panel",       [(ActivityType.SYSTEM_CONFIGURATION, 0.70)]),
    ("settings",            [(ActivityType.SYSTEM_CONFIGURATION, 0.60)]),
    ("registry editor",     [(ActivityType.SYSTEM_CONFIGURATION, 0.75)]),
    ("device manager",      [(ActivityType.SYSTEM_CONFIGURATION, 0.75)]),
]

# ─────────────────────────────────────────────────────────────────────────────
# Window-title pattern table
# ─────────────────────────────────────────────────────────────────────────────

# Each entry: (pattern, ActivityType, weight_boost, evidence_str)
# Evidence strings describe *supporting signals*, not ground truth.
# E.g. ".py extension visible" raises probability of CODING; it does not
# prove the user is writing Python code.
_TITLE_PATTERNS: List[Tuple[str, ActivityType, float, str]] = [
    # Coding — file-extension signals (raise CODING probability)
    (r"\.py\b",               ActivityType.CODING,      0.15, "Python file likely open"),
    (r"\.js\b|\.ts\b",       ActivityType.CODING,      0.15, "JS/TS file likely open"),
    (r"\.java\b",             ActivityType.CODING,      0.15, "Java file likely open"),
    (r"\.cpp\b|\.c\b|\.h\b", ActivityType.CODING,      0.15, "C/C++ file likely open"),
    (r"\.go\b",               ActivityType.CODING,      0.15, "Go file likely open"),
    (r"\.rs\b",               ActivityType.CODING,      0.15, "Rust file likely open"),
    (r"\.rb\b",               ActivityType.CODING,      0.12, "Ruby file likely open"),
    (r"\.php\b",              ActivityType.CODING,      0.12, "PHP file likely open"),
    (r"\.swift\b",            ActivityType.CODING,      0.15, "Swift file likely open"),
    (r"\.kt\b|\.kts\b",      ActivityType.CODING,      0.15, "Kotlin file likely open"),
    # Debugging signals in title
    (r"\bdebug\b|\bbreakpoint\b", ActivityType.DEBUGGING, 0.20, "Debug keyword inferred in title"),
    (r"\btest.*fail|fail.*test|pytest|unittest", ActivityType.DEBUGGING, 0.18, "Test failure signal in title"),
    (r"\berror\b|\btraceback\b|\bexception\b", ActivityType.DEBUGGING, 0.15, "Error/exception signal in title"),
    (r"\brun.*test|test.*run|pytest|jest|mocha", ActivityType.DEVELOPMENT, 0.15, "Test runner likely active"),
    # Documents
    (r"\.docx?\b|\.odt\b",  ActivityType.DOCUMENT_EDITING, 0.20, "Word document likely open"),
    (r"\.xlsx?\b|\.ods\b",  ActivityType.SPREADSHEET_WORK, 0.20, "Spreadsheet likely open"),
    (r"\.pptx?\b|\.odp\b",  ActivityType.PRESENTATION,     0.20, "Presentation file likely open"),
    (r"\.pdf\b",              ActivityType.RESEARCH,         0.15, "PDF likely open"),
    # Browser research signals
    (r"\bstack overflow\b",   ActivityType.RESEARCH,    0.25, "Stack Overflow likely in view"),
    (r"\bgithub\.com\b",      ActivityType.DEVELOPMENT, 0.20, "GitHub likely in browser"),
    (r"\bgitlab\.com\b",      ActivityType.DEVELOPMENT, 0.18, "GitLab likely in browser"),
    (r"\bdocs?\.\\b|documentation|readme|wiki", ActivityType.RESEARCH, 0.18, "Documentation likely in view"),
    (r"\byoutube(?:\.com)?\b",  ActivityType.MEDIA_CONSUMPTION, 0.25, "YouTube likely in browser"),
    (r"\bnetflix(?:\.com)?\b",  ActivityType.MEDIA_CONSUMPTION, 0.30, "Netflix likely in browser"),
    (r"\bgmail\.com\b|outlook\.com\b|mail\.", ActivityType.COMMUNICATION, 0.25, "Email likely in browser"),
    # Terminal context
    (r"\bgit\b",              ActivityType.DEVELOPMENT, 0.15, "git command likely visible"),
    (r"\bnpm\b|\byarn\b|\bpip\b|\bcargo\b", ActivityType.DEVELOPMENT, 0.18, "Package manager likely visible"),
    (r"\bdocker\b|\bkubectl\b", ActivityType.DEVELOPMENT, 0.20, "Container tooling likely visible"),
    (r"\bssh\b",              ActivityType.DEVELOPMENT, 0.15, "SSH session inferred"),
    # Presentation/meeting
    (r"\bpresent\b|\bslide\b", ActivityType.PRESENTATION, 0.15, "Presentation context inferred"),
    (r"\bmeeting\b|\bcall\b",  ActivityType.COMMUNICATION, 0.20, "Meeting context inferred"),
]

# ─────────────────────────────────────────────────────────────────────────────
# Duration signal thresholds
# ─────────────────────────────────────────────────────────────────────────────

_DURATION_THRESHOLDS: List[Tuple[float, float]] = [
    (300.0, 0.25),   # 5 min  → +0.25
    (120.0, 0.15),   # 2 min  → +0.15
    (30.0,  0.08),   # 30 sec → +0.08
    (8.0,   0.0),    # < 8 sec → no boost (debounce)
]


# ─────────────────────────────────────────────────────────────────────────────
# Signal extraction functions (pure, testable, no side effects)
# ─────────────────────────────────────────────────────────────────────────────

def extract_application_signals(app_name: str) -> SignalResult:
    """
    Extract activity signals from the active application name.
    Returns list of (ActivityType, weight, evidence_str).
    """
    if not app_name:
        return []
    low = app_name.lower()
    results: SignalResult = []
    for pat, entries in _APP_SIGNAL_TABLE:
        if pat in low:
            for act, weight in entries:
                results.append((act, weight, f"App: {app_name}"))
            break  # match first (most specific) entry
    if not results:
        results.append((ActivityType.GENERAL_DESKTOP, 0.20, f"Unknown app: {app_name[:30]}"))
    return results


def extract_window_title_signals(title: str, is_blocked: bool = False) -> SignalResult:
    """
    Extract activity signals from a privacy-filtered window title.
    If is_blocked, returns empty (protected context suppressed).
    """
    if is_blocked or not title:
        return []
    low = title.lower()
    results: SignalResult = []
    for pattern, act, weight, evidence in _TITLE_PATTERNS:
        if re.search(pattern, low):
            results.append((act, weight, evidence))
    return results


def compute_duration_boost(duration_s: float) -> Tuple[float, str]:
    """
    Compute confidence boost from sustained time in the same application.
    Returns (weight_boost, evidence_str).
    """
    for threshold, boost in _DURATION_THRESHOLDS:
        if duration_s >= threshold:
            return boost, f"Sustained {int(duration_s)}s in app"
    return 0.0, ""


def compute_idle_penalty(idle_s: float, idle_threshold_s: float) -> float:
    """
    Reduce activity confidence when user is idle.
    Returns a multiplier (0.0–1.0) to apply to the aggregated confidence.
    """
    if idle_s <= 0:
        return 1.0
    if idle_s >= idle_threshold_s:
        return 0.30   # very idle → confidence mostly suppressed
    ratio = idle_s / max(idle_threshold_s, 1.0)
    return max(0.30, 1.0 - ratio * 0.70)


def aggregate_signals(signals: SignalResult) -> Dict[ActivityType, Tuple[float, List[str]]]:
    """
    Aggregate a flat list of signals into a dict:
        ActivityType -> (total_weight, evidence_list)
    """
    acc: Dict[ActivityType, Tuple[float, List[str]]] = {}
    for act, weight, ev in signals:
        if act not in acc:
            acc[act] = (0.0, [])
        prev_w, prev_ev = acc[act]
        acc[act] = (prev_w + weight, prev_ev + ([ev] if ev else []))
    return acc
