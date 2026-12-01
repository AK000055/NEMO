"""
ORBIT — core/intent_router.py
==============================
Intent Router: the first component of the ORBIT Brain.

Every user command passes through this router *before* reaching the planner.
The router classifies intent only — it never executes actions.

Architecture
------------
Three-stage routing pipeline:

  Stage 1  Rule / regex matching
           Fast deterministic classification using keyword tables and regex
           patterns.  Completes in < 20 ms.  Returns immediately when
           confidence >= HIGH_CONFIDENCE (0.85).

  Stage 2  LLM classification (optional, configurable)
           When Stage 1 confidence is insufficient AND an LLM provider is
           available, the existing LLMEngine.ask() is used to classify.
           The LLM is asked for JSON only; malformed responses are caught
           gracefully and fall through to Stage 3.

  Stage 3  Fallback
           Returns intent="ambiguous" with confidence=0.0.
           Never raises, never guesses, never crashes.

Data model
----------
  IntentResult  — immutable classification output (all 8 fields)
  INTENT_REGISTRY — centralized dict of all supported intent names

Integration
-----------
  In ORBITRuntime.run():
      intent_result = self.router.classify(resolved_command)
      self.intent_history.append(intent_result)

  In main.py CLI:
      intent_debug <text>     — classify and print full breakdown
      intent_history          — print rolling last-25 results

Usage
-----
  from core.intent_router import IntentRouter, IntentResult, INTENT_REGISTRY

  router = IntentRouter(llm=llm_engine, verbose=True)
  result = router.classify("open chrome and search AI news")

  print(result.intent)     # "desktop.open"
  print(result.confidence) # 0.97
  print(result.source)     # "regex"
  print(result.entities)   # ["chrome"]
  print(result.classification_time_ms)  # 0.3

  # rolling history is managed by ORBITRuntime — see main.py
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from core.llm_engine import LLMEngine

# ══════════════════════════════════════════════════════════════════════════════
# Logger
# ══════════════════════════════════════════════════════════════════════════════

_log = logging.getLogger("orbit.intent_router")


# ══════════════════════════════════════════════════════════════════════════════
# Configurable thresholds
# ══════════════════════════════════════════════════════════════════════════════

HIGH_CONFIDENCE: float = 0.85   # Rule match → return immediately
LOW_CONFIDENCE:  float = 0.60   # Below this → classify as "ambiguous"
HISTORY_SIZE:    int   = 25     # Maximum entries in the rolling intent history


# ══════════════════════════════════════════════════════════════════════════════
# Centralized intent registry
# ══════════════════════════════════════════════════════════════════════════════

INTENT_REGISTRY: Dict[str, str] = {
    # Browser
    "browser.search":       "Web / search-engine query",
    "browser.open":         "Open a website or URL",
    # Desktop
    "desktop.open":         "Launch an application",
    "desktop.close":        "Close an application or window",
    "desktop.settings":     "Open system or application settings",
    # Filesystem
    "filesystem":           "File or directory operation",
    # Vision
    "vision.describe":      "Describe or capture the screen",
    "vision.find":          "Find a text element or widget on screen",
    "vision.click":         "Click an element on screen",
    # Memory / context
    "memory.query":         "Query stored user memory",
    "context.query":        "Ask about current context or activity",
    # Automation
    "automation.workflow":  "Multi-step workflow or macro",
    # Windows UI Automation (Phase 27A / 27B.2 / 27B.3)
    "uia.discover_windows": "Discover eligible top-level Windows application windows",
    "uia.inspect_window":   "Inspect the bounded UI Automation element tree of a window",
    "uia.inspect_element":  "Inspect accessibility properties of a specific UI element",
    "uia.set_focus":        "Set focus to a Windows UI element",
    "uia.invoke_element":   "Invoke a Windows UI control via UI Automation",
    "uia.set_value":        "Set a text or value on a Windows UI control via UI Automation",
    "uia.scroll_vertical":  "Scroll a scrollable Windows UI container vertically",
    "uia.scroll_horizontal":"Scroll a scrollable Windows UI container horizontally",
    "uia.set_scroll_percent":"Set explicit scroll percentage on a Windows UI container",
    "uia.scroll_into_view": "Scroll a Windows UI element into its container viewport",
    "uia.get_scroll_state": "Read scroll state and bounds of a Windows UI container",
    "uia.expand":           "Expand a collapsible Windows UI element",
    "uia.collapse":         "Collapse an expanded Windows UI element",
    "uia.toggle_expand":    "Toggle expand/collapse state on a Windows UI element",
    "uia.get_expand_state": "Read expand/collapse state of a Windows UI element",
    "uia.get_toggle_state": "Read toggle state of a Windows UI control",
    "uia.toggle":           "Toggle a Windows UI checkbox or toggle control",
    "uia.set_toggle_state": "Set a Windows UI toggle control to a specific desired state",
    "uia.execute_manifest": "Execute an approved immutable multi-step UIA manifest",
    "uia.find_virtualized_item": "Find a virtualized item inside a Windows UI container",
    "uia.realize_virtualized_item": "Realize a virtualized Windows UI element into view",
    "uia.get_selection": "Read selected items from a Windows UI list or container",
    "uia.get_selection_capabilities": "Read selection capabilities of a Windows UI control",
    "uia.select_item": "Select an item inside a Windows UI list or selectable container",
    "uia.add_to_selection": "Add an item to a multi-select Windows UI list or container",
    "uia.remove_from_selection": "Remove an item from selection in a Windows UI container",
    "uia.select_combobox_item": "Select an item in a Windows UI ComboBox dropdown",
    "uia.find_menu_items": "Discover hierarchical menu items in a Windows application",
    "uia.navigate_menu_path": "Navigate hierarchical submenus without invoking leaf actions",
    "uia.activate_menu_item": "Activate a leaf menu item in a Windows application",
    # Application Agent (Phase 18) — Universal Desktop Agent
    "application.task":     "Accomplish a computer task using the universal desktop agent",
    "application.create":   "Create a document, presentation, spreadsheet, or file",
    "application.open":     "Open a file in an appropriate application",
    "application.edit":     "Edit an existing document or file",
    "application.save":     "Save the current document or file",
    "application.status":   "Query the status of the active application task",
    "application.cancel":   "Cancel the active application task",
    # Productivity
    "calendar":             "Calendar or scheduling operation",
    "communication":        "Email, chat, or messaging",
    "media":                "Music, video, or media control",
    # System
    "system.control":       "Power, volume, brightness, or OS control",
    # Knowledge / chat
    "coding":               "Code question, debug, or programming task",
    "knowledge.question":   "General factual or educational Q&A",
    "general.chat":         "Casual conversation or greeting",
    # Phase 21A: Presence mode switching
    "presence.mode_switch": "Switch NEMO Presence mode (OFF / SIMPLE / LIVE / HYPER)",
    "presence.status":      "Query current NEMO Presence mode and observation state",
    # Sentinel values
    "unknown":              "No matching intent found",
    "ambiguous":            "Confidence below classification threshold",
}


# All valid intent keys (frozen for fast membership tests)
_VALID_INTENTS: frozenset = frozenset(INTENT_REGISTRY.keys())


# ══════════════════════════════════════════════════════════════════════════════
# IntentResult dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class IntentResult:
    """
    Output of :meth:`IntentRouter.classify`.

    Attributes
    ----------
    intent : str
        One of the keys in :data:`INTENT_REGISTRY`.
    confidence : float
        Classification confidence in [0.0, 1.0].
    reason : str
        Human-readable explanation of why this intent was chosen.
    method : str
        Coarse pipeline stage: ``"rule"`` | ``"llm"`` | ``"fallback"``.
    source : str
        Fine-grained mechanism:
        ``"regex"``   — regex pattern matched in Stage 1
        ``"rule"``    — keyword-table rule matched in Stage 1
        ``"llm"``     — LLM JSON response used in Stage 2
        ``"memory"``  — reserved for future memory-aware routing
        ``"vision"``  — reserved for future vision-aware routing
        ``"fallback"`` — nothing matched; returned as ambiguous
    entities : List[str]
        Key entities extracted from the command (app names, queries, …).
    metadata : Dict[str, Any]
        Arbitrary extra data; reserved for future planner use.
    classification_time_ms : float
        Wall-clock time in milliseconds for this classification call.
    """

    intent:                  str
    confidence:              float
    reason:                  str
    method:                  str
    source:                  str
    entities:                List[str]             = field(default_factory=list)
    metadata:                Dict[str, Any]        = field(default_factory=dict)
    classification_time_ms:  float                 = 0.0

    # Allow hashability with mutable defaults via frozen + field
    def __post_init__(self) -> None:
        # Coerce mutable defaults to tuples for true immutability when frozen
        object.__setattr__(self, "entities", list(self.entities))
        object.__setattr__(self, "metadata", dict(self.metadata))

    def __repr__(self) -> str:          # pragma: no cover
        return (
            f"IntentResult("
            f"intent={self.intent!r}, "
            f"confidence={self.confidence:.2f}, "
            f"method={self.method!r}, "
            f"source={self.source!r}, "
            f"entities={self.entities!r}, "
            f"time={self.classification_time_ms:.1f}ms)"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Rule tables
# ══════════════════════════════════════════════════════════════════════════════

# Each entry: (intent, confidence, reason, source, compiled_regex)
# Ordered by priority — first match wins.
_RULE_TABLE: List[Tuple[str, float, str, str, re.Pattern]] = []


def _r(pattern: str, intent: str, confidence: float, reason: str,
        source: str = "regex") -> Tuple[str, float, str, str, re.Pattern]:
    """Helper: compile one rule entry."""
    return (intent, confidence, reason, source,
            re.compile(pattern, re.IGNORECASE))


def _build_rule_table() -> List[Tuple[str, float, str, str, re.Pattern]]:
    """
    Build the ordered rule table.  Called once at import time.

    Rules are ordered from most-specific (highest confidence) to least-specific.
    The first matching rule wins — no scoring accumulation.
    """
    return [
        # ── Phase 21A: Presence mode switching (highest priority — before system.control) ──
        # These rules fire before any other rules to prevent "turn off" from
        # accidentally matching system.control shutdown rules.
        _r(r"\bnemo[,\s]+turn\s+off\b|\bturn\s+(yourself\s+)?off\s*,?\s*nemo\b",
           "presence.mode_switch", 0.99, "Presence OFF command (NEMO-addressed)."),
        _r(r"\b(switch\s+to|go\s+(?:into\s+)?|enable\s+)?simple\s+mode\b|\bgo\s+simple\b",
           "presence.mode_switch", 0.98, "Presence SIMPLE mode command."),
        _r(r"\b(switch\s+to|go\s+(?:into\s+)?|enable\s+)?live\s+mode\b|\bgo\s+live\b",
           "presence.mode_switch", 0.98, "Presence LIVE mode command."),
        _r(r"\b(switch\s+to|go\s+(?:into\s+)?|enable\s+)?hyper\s+mode\b|\bgo\s+hyper\b",
           "presence.mode_switch", 0.98, "Presence HYPER mode command."),
        _r(r"\b(presence\s+status|nemo\s+status|what\s+(mode|presence)|current\s+mode)\b",
           "presence.status", 0.97, "Presence status query."),
        # ── System control (shutdown / restart / sleep) ─────────────────────
        _r(r"\b(shutdown|shut down|power off|turn off (the )?pc)\b",
           "system.control", 0.97, "Power-off command detected."),
        _r(r"\b(restart|reboot|boot|reset (the )?pc)\b",
           "system.control", 0.96, "Restart / reboot command detected."),
        _r(r"\b(sleep|hibernate|suspend)\b",
           "system.control", 0.93, "Sleep / hibernate command detected."),
        _r(r"\b(volume (up|down|mute)|mute|unmute|increase volume|decrease volume|"
           r"turn (up|down) (the )?volume)\b",
           "system.control", 0.95, "Volume control command detected."),
        _r(r"\b(brightness (up|down)|increase brightness|decrease brightness)\b",
           "system.control", 0.94, "Brightness control command detected."),

        # ── Browser open — URL (MUST come before desktop.open to avoid “open youtube”
        # being caught by the generic app-name pattern) ───────────────────────
        _r(r"\b(go to|navigate to|open|visit)\s+"
           r"(https?://\S+|www\.\S+|"
           r"(google|youtube|github|reddit|twitter|x\.com|instagram|facebook|"
           r"linkedin|netflix|amazon|stackoverflow|wikipedia|chatgpt|openai|"
           r"gmail|outlook|notion|discord|slack|twitch|pinterest|tiktok)"
           r"(\.(com|org|net|io|co|uk|de|fr))?)\b",
           "browser.open", 0.97, "Website open command detected."),

        # ── Desktop settings ────────────────────────────────────────────────
        _r(r"\b(open (system )?settings|settings|preferences|control panel|"
           r"display settings|sound settings|network settings|bluetooth settings|"
           r"wifi settings)\b",
           "desktop.settings", 0.97, "System settings command detected."),

        # ── Desktop open ────────────────────────────────────────────────────
        _r(r"\b(open|launch|start|run|execute)\s+"
           r"(chrome|firefox|edge|safari|brave|opera|"
           r"notepad|wordpad|word|excel|powerpoint|"
           r"spotify|vlc|winamp|itunes|"
           r"slack|teams|discord|zoom|skype|"
           r"vs code|vscode|visual studio|intellij|pycharm|"
           r"terminal|cmd|powershell|bash|"
           r"file explorer|explorer|task manager|taskmgr|"
           r"calculator|paint|camera|"
           r"\w+)\b",
           "desktop.open", 0.96, "Application launch command detected."),

        # ── Vision ──────────────────────────────────────────────────────────
        _r(r"\b(describe (the )?screen|what('s| is) on (the )?screen|"
           r"take (a )?screenshot|capture (the )?screen)\b",
           "vision.describe", 0.97, "Screen description / capture command."),
        _r(r"\b(find (text|element|button|icon|word|label)|"
           r"locate (text|element|button|icon|word|label)|"
           r"look for (text|element|button|icon|word|label))\b",
           "vision.find", 0.95, "Visual element search detected."),
        _r(r"\b(click (on |the )?(button|icon|element|link|text|label)|"
           r"press (the )?(button|icon|element))\b",
           "vision.click", 0.95, "Visual click command detected."),

        # ── Windows UI Automation (Phase 27A) ───────────────────────────────
        _r(r"\b(discover|list|enumerate|show)\s+(open\s+|top[\s-]level\s+|visible\s+|uia\s+)?windows\b|"
           r"\buia\s+discover\b",
           "uia.discover_windows", 0.96, "UIA window discovery intent detected."),
        _r(r"\b(inspect|dump|read)\s+(the\s+)?(uia\s+)?(window(\s+tree)?|accessibility\s+tree)\b|"
           r"\buia\s+inspect\s+window\b",
           "uia.inspect_window", 0.96, "UIA window tree inspection intent detected."),
        _r(r"\b(inspect|examine)\s+(the\s+)?(uia|ui|accessibility)\s+(element|control)\b|"
           r"\buia\s+inspect\s+element\b",
           "uia.inspect_element", 0.95, "UIA element inspection intent detected."),
        _r(r"\b(focus|set\s+focus(\s+on)?)\s+(the\s+)?(uia\s+|ui\s+|accessibility\s+)?(element|control|window)\b|"
           r"\buia\s+set_focus\b",
           "uia.set_focus", 0.95, "UIA set focus intent detected."),
        _r(r"\b(invoke|activate)\s+(the\s+)?(uia|ui|accessibility)\s+(element|control|button)\b|"
           r"\buia\s+invoke\b",
           "uia.invoke_element", 0.96, "UIA invoke element intent detected."),
        _r(r"\bset\s+(the\s+)?(uia|ui|accessibility)\s+(element|control|field)\s+value\b|"
           r"\buia\s+set_value\b",
           "uia.set_value", 0.96, "UIA set value intent detected."),

        # ── Desktop close ───────────────────────────────────────────────────
        _r(r"\b(close|quit|exit|kill|terminate)\s+(app|application|program|window|"
           r"chrome|firefox|spotify|notepad|vlc|slack|teams|discord|zoom|word|excel|"
           r"powerpoint|explorer|terminal|cmd|powershell)\b",
           "desktop.close", 0.96, "Application close command detected."),
        _r(r"\b(close|quit|exit|kill)\s+\w+",
           "desktop.close", 0.82, "Generic close command detected.", "rule"),

        # ── Browser search ──────────────────────────────────────────────────
        _r(r"\b(search|google|look up|find|look for|search for|"
           r"search on google|google for|search the web for)\s+.+",
           "browser.search", 0.95, "Web search intent detected."),
        _r(r"\bsearch\b",
           "browser.search", 0.88, "Search keyword detected.", "rule"),
        _r(r"\b(youtube search|search youtube|find (on |a )?youtube)\b",
           "browser.search", 0.96, "YouTube search intent detected."),
        _r(r"\b(what is|what are|who is|who are|where is|when (is|was|did)|"
           r"how (do|does|did|can|to)|why (is|does|did)|"
           r"explain|define|definition of|meaning of|tell me about)\b",
           "knowledge.question", 0.90, "Question / explanatory query detected."),

        # ── Filesystem ──────────────────────────────────────────────────────
        _r(r"\b(open|create|delete|move|copy|rename|find|list|show)\s+"
           r"(an? )?(file|folder|directory|document|files|folders)\b",
           "filesystem", 0.95, "File system operation detected."),
        _r(r"\b(download|upload|save|export|import)\s+(file|document|data)\b",
           "filesystem", 0.92, "File transfer / save operation detected."),

        # ── Memory query ────────────────────────────────────────────────────
        _r(r"\b(remember|recall|what did i|memory|my (preferences|settings|history)|"
           r"do you remember|have i (told you|mentioned)|"
           r"what do you know about me)\b",
           "memory.query", 0.93, "Memory query intent detected."),

        # ── Context query ───────────────────────────────────────────────────
        _r(r"\b(what am i (doing|working on)|current (task|activity|context)|"
           r"what('s| is) (going on|my context|active)|"
           r"continue (my|the) (work|task)|summarize (my )?context|"
           r"what were? (the )?recent|suggest next)\b",
           "context.query", 0.94, "Context awareness query detected."),

        # ── Automation workflow ─────────────────────────────────────────────
        _r(r"\b(automate|create (a )?workflow|run (a )?workflow|"
           r"record (a )?macro|play (a )?macro|schedule (a )?task|"
           r"set (up )?a routine)\b",
           "automation.workflow", 0.93, "Workflow / automation intent detected."),

        # ── Calendar ────────────────────────────────────────────────────────
        _r(r"\b(add (an? )?event|create (an? )?event|schedule (a )?meeting|"
           r"set (a )?reminder|my (calendar|schedule|agenda)|"
           r"what('s| is) (on )?my (calendar|schedule|agenda))\b",
           "calendar", 0.94, "Calendar or scheduling intent detected."),

        # ── Communication ───────────────────────────────────────────────────
        _r(r"\b(send (an? )?email|compose (an? )?email|reply to|"
           r"send (a )?message|check (my )?(email|messages|inbox|mail)|"
           r"open (gmail|outlook|mail|email))\b",
           "communication", 0.95, "Email / messaging intent detected."),

        # ── Media ───────────────────────────────────────────────────────────
        _r(r"\b(play|pause|stop|skip|next (track|song)|previous (track|song)|"
           r"shuffle|repeat|add to (queue|playlist))\b",
           "media", 0.94, "Media playback intent detected."),
        _r(r"\b(play\s+\w[\w\s]*(on spotify|on youtube|on vlc)?)\b",
           "media", 0.92, "Music play request detected."),

        # ── Coding ──────────────────────────────────────────────────────────
        _r(r"\b(write (a )?function|write (a )?class|write (a )?script|"
           r"debug|fix (the )?bug|code review|explain (the )?code|"
           r"refactor|implement|how (do i|to) (code|program|implement)|"
           r"programming|algorithm|data structure|regex|api|unit test)\b",
           "coding", 0.93, "Coding / programming task detected."),
        _r(r"\b(python|javascript|typescript|java|c\+\+|rust|go|kotlin|"
           r"ruby|php|bash|powershell)\b",
           "coding", 0.85, "Programming language keyword detected.", "rule"),

        # ── General chat ────────────────────────────────────────────────────
        _r(r"^\s*(hi|hello|hey|howdy|good (morning|afternoon|evening)|"
           r"what'?s up|sup|yo)\b",
           "general.chat", 0.95, "Greeting / casual chat detected."),
        _r(r"\b(how are you|how do you do|you good|tell me a joke|"
           r"are you (an ai|a robot|sentient))\b",
           "general.chat", 0.92, "Casual conversation detected."),
    ]


# Build at import time (once)
_RULE_TABLE = _build_rule_table()


# ══════════════════════════════════════════════════════════════════════════════
# Entity extraction
# ══════════════════════════════════════════════════════════════════════════════

# Patterns: (compiled_regex, group_index_or_None)
_ENTITY_PATTERNS: List[Tuple[re.Pattern, Optional[int]]] = [
    # "open <app>"  / "launch <app>" / "close <app>"
    (re.compile(
        r"\b(?:open|launch|start|run|close|quit|kill)\s+"
        r"([a-zA-Z][\w\s\-\.]{1,30}?)(?:\s+(?:and|then|,|$)|\s*$)",
        re.IGNORECASE,
    ), 1),
    # "search <query>"
    (re.compile(
        r"\b(?:search|google|find|look up)\s+(?:for\s+)?(.+?)(?:\s+(?:on|in|at)\s+\w+)?$",
        re.IGNORECASE,
    ), 1),
    # "play <song/artist>"
    (re.compile(
        r"\bplay\s+(.+?)(?:\s+(?:on|in|with)\s+\w+)?$",
        re.IGNORECASE,
    ), 1),
    # "explain <concept>" / "define <concept>" / "what is <concept>"
    (re.compile(
        r"\b(?:explain|define|what is|what are|meaning of|definition of)\s+(.+?)[\?.]?\s*$",
        re.IGNORECASE,
    ), 1),
    # "find <text> on screen"
    (re.compile(
        r"\bfind\s+(.+?)\s+(?:on|in)\s+(?:the\s+)?screen",
        re.IGNORECASE,
    ), 1),
    # URLs
    (re.compile(r"(https?://\S+|www\.\S+)", re.IGNORECASE), 1),
]


def _extract_entities(command: str) -> List[str]:
    """
    Extract key entities from *command* using regex patterns.

    Returns a deduplicated, stripped list of strings.  Each entity is at most
    50 characters (prevents bloat from free-form text matches).
    """
    seen: dict = {}          # insertion-ordered dedup
    for pattern, group in _ENTITY_PATTERNS:
        m = pattern.search(command)
        if m:
            try:
                raw = m.group(group).strip() if group is not None else m.group(0).strip()
            except IndexError:
                continue
            # Split on common conjunctions to get individual terms
            parts = re.split(r"\s+(?:and|then|,)\s+", raw, flags=re.IGNORECASE)
            for part in parts:
                part = part.strip().rstrip(".,?!").strip()
                if part and len(part) <= 50:
                    seen[part.lower()] = part   # preserve original case
    return list(seen.values())


# ══════════════════════════════════════════════════════════════════════════════
# LLM prompt helpers
# ══════════════════════════════════════════════════════════════════════════════

_LLM_INTENT_LIST = ", ".join(
    k for k in INTENT_REGISTRY if k not in ("unknown", "ambiguous")
)

_LLM_PROMPT_TEMPLATE = """\
You are an intent classifier for an AI desktop assistant called ORBIT.

Classify the following user command into exactly ONE intent from the list below.
Reply ONLY with a valid JSON object — no explanation, no markdown, no extra text.

Available intents:
{intents}

JSON format:
{{"intent": "<intent_key>", "confidence": <float 0.0-1.0>, "reason": "<one sentence>"}}

User command: "{command}"
"""


def _build_llm_prompt(command: str) -> str:
    return _LLM_PROMPT_TEMPLATE.format(
        intents=_LLM_INTENT_LIST,
        command=command.replace('"', "'"),
    )


def _parse_llm_response(response: str) -> Optional[Tuple[str, float, str]]:
    """
    Parse the LLM's JSON reply.

    Returns (intent, confidence, reason) or None on any failure.
    Never raises.
    """
    if not response or not isinstance(response, str):
        return None
    # Strip code fences if the LLM added them
    cleaned = re.sub(r"```(?:json)?|```", "", response).strip()
    # Find the first {...} block
    m = re.search(r"\{[^{}]+\}", cleaned, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (json.JSONDecodeError, ValueError):
        return None

    intent     = str(data.get("intent", "")).strip()
    confidence = float(data.get("confidence", 0.0))
    reason     = str(data.get("reason", "LLM classification.")).strip()

    if intent not in _VALID_INTENTS:
        _log.debug("LLM returned unknown intent %r — discarding.", intent)
        return None
    if not (0.0 <= confidence <= 1.0):
        confidence = max(0.0, min(1.0, confidence))

    return intent, confidence, reason


# ══════════════════════════════════════════════════════════════════════════════
# IntentRouter
# ══════════════════════════════════════════════════════════════════════════════

class IntentRouter:
    """
    Three-stage intent classifier for ORBIT commands.

    Parameters
    ----------
    llm : LLMEngine, optional
        The shared :class:`LLMEngine` instance from :class:`ORBITRuntime`.
        When *None* or *use_llm=False*, Stage 2 is skipped entirely.
    use_llm : bool
        Enable / disable the LLM classification stage.  Default ``True``.
        Can be toggled at runtime via :attr:`use_llm`.
    verbose : bool
        Print ``[INTENT]`` lines to stdout for every classification.

    Thread safety
    -------------
    Each :meth:`classify` call is independent and stateless (no shared mutable
    state beyond the compiled rule table built at import time).  Safe to call
    from multiple threads simultaneously provided the *llm* object is also
    thread-safe.
    """

    def __init__(
        self,
        llm:     Optional["LLMEngine"] = None,
        use_llm: bool = True,
        verbose: bool = False,
    ) -> None:
        self._llm     = llm
        self.use_llm  = use_llm
        self._verbose = verbose

    # ── Public API ────────────────────────────────────────────────────────────

    def classify(self, command: str) -> IntentResult:
        """
        Classify *command* through the three-stage pipeline.

        Parameters
        ----------
        command : str
            Raw (or reference-resolved) user command.

        Returns
        -------
        IntentResult
            Always returns a valid result.  Never raises.
        """
        t0 = time.perf_counter()
        result = self._classify_internal(command.strip() if command else "")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        # Attach timing to result (frozen dataclass → use object.__setattr__)
        object.__setattr__(result, "classification_time_ms", round(elapsed_ms, 2))
        self._log(command, result)
        return result

    def classify_many(self, commands: List[str]) -> List[IntentResult]:
        """Classify a list of commands; returns results in the same order."""
        return [self.classify(c) for c in commands]

    # ── Internal pipeline ────────────────────────────────────────────────────

    def _classify_internal(self, command: str) -> IntentResult:
        """Run stages 1-3; timing is added by the caller."""
        if not command:
            return self._fallback("Empty command.", command)

        entities = _extract_entities(command)

        # ── Stage 1: Rule / regex matching ────────────────────────────────
        stage1 = self._stage1_rule(command, entities)
        if stage1 is not None and stage1.confidence >= HIGH_CONFIDENCE:
            return stage1

        # ── Stage 2: LLM classification (optional) ────────────────────────
        if self.use_llm and self._llm is not None and self._llm.is_available():
            stage2 = self._stage2_llm(command, entities)
            if stage2 is not None and stage2.confidence >= LOW_CONFIDENCE:
                return stage2

        # Use Stage 1 result if above LOW_CONFIDENCE even if < HIGH
        if stage1 is not None and stage1.confidence >= LOW_CONFIDENCE:
            return stage1

        # ── Stage 3: Fallback ─────────────────────────────────────────────
        return self._fallback(
            "No rule or LLM classification exceeded confidence threshold.",
            command,
            entities=entities,
        )

    # ── Stage 1 ───────────────────────────────────────────────────────────────

    def _stage1_rule(
        self, command: str, entities: List[str]
    ) -> Optional[IntentResult]:
        """Iterate the rule table; return the first match above 0."""
        best: Optional[Tuple[str, float, str, str]] = None

        for intent, confidence, reason, source, pattern in _RULE_TABLE:
            if pattern.search(command):
                if best is None or confidence > best[1]:
                    best = (intent, confidence, reason, source)

        if best is None:
            return None

        intent, confidence, reason, source = best
        return IntentResult(
            intent=intent,
            confidence=confidence,
            reason=reason,
            method="rule",
            source=source,
            entities=entities,
            metadata={},
            classification_time_ms=0.0,   # timing added by classify()
        )

    # ── Stage 2 ───────────────────────────────────────────────────────────────

    def _stage2_llm(
        self, command: str, entities: List[str]
    ) -> Optional[IntentResult]:
        """Ask the active LLM provider for JSON intent classification."""
        prompt   = _build_llm_prompt(command)
        try:
            response = self._llm.ask(prompt)           # type: ignore[union-attr]
        except Exception as exc:
            _log.warning("[INTENT] LLM ask() raised: %s", exc)
            return None

        if response is None or response.startswith("[LLM ERROR]"):
            _log.debug("[INTENT] LLM returned no usable response.")
            return None

        parsed = _parse_llm_response(response)
        if parsed is None:
            _log.warning("[INTENT] LLM response could not be parsed as JSON: %r", response[:200])
            return None

        intent, confidence, reason = parsed
        return IntentResult(
            intent=intent,
            confidence=confidence,
            reason=reason,
            method="llm",
            source="llm",
            entities=entities,
            metadata={"llm_raw": response[:500]},
            classification_time_ms=0.0,
        )

    # ── Stage 3 ───────────────────────────────────────────────────────────────

    def _fallback(
        self,
        reason:   str,
        command:  str,
        entities: Optional[List[str]] = None,
    ) -> IntentResult:
        return IntentResult(
            intent="ambiguous",
            confidence=0.0,
            reason=reason,
            method="fallback",
            source="fallback",
            entities=entities or [],
            metadata={"original_command": command},
            classification_time_ms=0.0,
        )

    # ── Logging ───────────────────────────────────────────────────────────────

    def _log(self, command: str, result: IntentResult) -> None:
        """Emit a structured [INTENT] log line."""
        msg = (
            f"[INTENT] Input: {command!r}  "
            f"Intent: {result.intent}  "
            f"Conf: {result.confidence:.2f}  "
            f"Method: {result.method}  "
            f"Source: {result.source}  "
            f"Entities: {result.entities!r}  "
            f"Time: {result.classification_time_ms:.1f}ms"
        )
        _log.info(msg)
        if self._verbose:
            print(f"  {msg}")

    # ── Repr ──────────────────────────────────────────────────────────────────

    def __repr__(self) -> str:          # pragma: no cover
        llm_state = "llm=available" if (
            self._llm and self._llm.is_available()
        ) else "llm=unavailable"
        return (
            f"IntentRouter("
            f"use_llm={self.use_llm}, "
            f"{llm_state}, "
            f"rules={len(_RULE_TABLE)})"
        )
