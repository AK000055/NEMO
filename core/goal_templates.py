"""
ORBIT — core/goal_templates.py
================================
Semantic goal template library with fuzzy matching and memory injection.

Purpose
-------
High-level compound goals like "setup coding workspace" don't decompose into
parsable sub-commands via conjunction splitting because they contain NO
conjunctions. They express a *multi-step intent* in a single phrase.

This module gives the TaskPlanner a template lookup layer that:
  1. Recognises compound goals via semantic keyword matching.
  2. Expands them into ordered lists of sub-command strings.
  3. Injects memory preferences (editor, folder, browser) at expansion time.
  4. Falls back to heuristic verb extraction when no template matches.

Architecture Position
---------------------
TaskPlanner.generate_plan()  →  GoalTemplateEngine.match_and_expand()
  if template found  →  sub-command strings  →  AgentPlanner per sub-command
  if no template     →  heuristic_expand()   →  sub-command strings

Template schema
---------------
  GOAL_TEMPLATES: Dict[str, GoalTemplate]

  Each GoalTemplate:
    name:        Canonical template identifier key.
    description: Human-readable purpose.
    steps:       Ordered list of sub-command strings (may contain {memory_key}).
    aliases:     Alternative trigger phrases mapped to this template.
    keywords:    Individual tokens that, when 3+ match, indicate this template.
    intent_tags: Free-form tags for search/filter.

Memory substitution
-------------------
  Step strings support {placeholder} syntax resolved against a memory dict:

    "open {favorite_editor}"   →  "open code"       (if memory has that)
    "open {coding_folder}"     →  "open D:/Projects"

  Unresolved placeholders fall back to the literal string inside the braces
  (e.g. "editor"), which the AgentPlanner then handles as a generic term.

Debug logging prefix: [TEMPLATES]
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("orbit.goal_templates")

# ══════════════════════════════════════════════════════════════════════════════
# GoalTemplate dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class GoalTemplate:
    """
    One semantic goal template.

    Attributes
    ----------
    name:        Canonical key used in GOAL_TEMPLATES dict.
    description: Human-readable summary.
    steps:       Ordered sub-command strings. May contain {memory_key}
                 placeholders that are resolved at expansion time.
    aliases:     Full-phrase aliases that map to this template.
    keywords:    Individual tokens; 3+ matching tokens trigger this template.
    intent_tags: Free-form category tags (e.g. "coding", "research").
    min_keyword_hits: Minimum number of keyword tokens needed to match
                      via keyword scoring (default 2).
    """
    name:             str
    description:      str
    steps:            List[str]
    aliases:          List[str]            = field(default_factory=list)
    keywords:         List[str]            = field(default_factory=list)
    intent_tags:      List[str]            = field(default_factory=list)
    min_keyword_hits: int                  = 2


# ══════════════════════════════════════════════════════════════════════════════
# GOAL_TEMPLATES — the master template library
# ══════════════════════════════════════════════════════════════════════════════

GOAL_TEMPLATES: Dict[str, GoalTemplate] = {

    # ── Coding / Development ──────────────────────────────────────────────────

    "coding_workspace": GoalTemplate(
        name        = "coding_workspace",
        description = "Set up a full coding/development environment",
        steps = [
            "open {favorite_editor}",
            "open {coding_folder}",
            "open github",
            "open stackoverflow",
        ],
        aliases = [
            "setup coding workspace",
            "prepare coding workspace",
            "open coding setup",
            "start development session",
            "setup dev environment",
            "prepare development environment",
            "start coding session",
            "open coding environment",
            "launch development workspace",
            "set up coding",
            "setup workspace",
            "start dev session",
            "coding setup",
            "dev workspace",
            "development workspace",
            "open dev tools",
            "setup development",
        ],
        keywords     = ["coding", "workspace", "development", "dev", "setup",
                        "editor", "environment", "code", "programming"],
        intent_tags  = ["coding", "development"],
        min_keyword_hits = 2,
    ),

    "python_dev": GoalTemplate(
        name        = "python_dev",
        description = "Python-specific development session",
        steps = [
            "open {favorite_editor}",
            "open {coding_folder}",
            "open github",
            "search python documentation",
        ],
        aliases = [
            "python development",
            "python workspace",
            "python coding session",
            "start python",
            "python project",
            "open python workspace",
        ],
        keywords     = ["python", "coding", "development", "programming"],
        intent_tags  = ["coding", "python"],
    ),

    # ── Research ──────────────────────────────────────────────────────────────

    "research_ai_news": GoalTemplate(
        name        = "research_ai_news",
        description = "Research the latest developments in artificial intelligence",
        steps = [
            "search latest AI news",
            "open github",
            "search AI research papers",
        ],
        aliases = [
            "research latest ai news",
            "research ai news",
            "research artificial intelligence news",
            "find ai news",
            "look up ai news",
            "check ai news",
            "research ai updates",
            "find latest ai updates",
            "ai research session",
            "research machine learning news",
            "find ml news",
        ],
        keywords     = ["research", "ai", "artificial", "intelligence",
                        "news", "latest", "machine", "learning", "ml"],
        intent_tags  = ["research", "ai"],
    ),

    "research_generic": GoalTemplate(
        name        = "research_generic",
        description = "Generic research and information gathering session",
        steps = [
            "search {topic}",
            "open google",
        ],
        aliases = [
            "research session",
            "information gathering",
            "do research",
            "start research",
        ],
        keywords     = ["research", "information", "study", "investigate", "explore"],
        intent_tags  = ["research"],
        min_keyword_hits = 1,
    ),

    # ── Study ─────────────────────────────────────────────────────────────────

    "study_session": GoalTemplate(
        name        = "study_session",
        description = "Prepare a focused study session with resources",
        steps = [
            "open {favorite_editor}",
            "open google",
            "search study resources {topic}",
        ],
        aliases = [
            "prepare study session",
            "start study session",
            "study session",
            "open study tools",
            "study setup",
            "prepare for studying",
            "studying session",
            "learning session",
            "prepare learning session",
            "start learning",
        ],
        keywords     = ["study", "studying", "learning", "session", "prepare", "focus"],
        intent_tags  = ["study", "learning"],
    ),

    # ── Productivity ──────────────────────────────────────────────────────────

    "productivity_apps": GoalTemplate(
        name        = "productivity_apps",
        description = "Open a suite of productivity applications",
        steps = [
            "open {favorite_editor}",
            "open gmail",
            "open google",
            "open calendar",
        ],
        aliases = [
            "open productivity apps",
            "start productivity session",
            "productivity setup",
            "work session",
            "start work session",
            "morning productivity",
            "open work tools",
            "launch productivity apps",
            "productivity workspace",
        ],
        keywords     = ["productivity", "apps", "work", "session", "tools"],
        intent_tags  = ["productivity", "work"],
    ),

    "morning_routine": GoalTemplate(
        name        = "morning_routine",
        description = "Morning routine: emails, news, calendar",
        steps = [
            "open gmail",
            "search morning news",
            "open google calendar",
        ],
        aliases = [
            "morning routine",
            "morning setup",
            "start morning",
            "morning workflow",
            "morning session",
            "start my day",
        ],
        keywords     = ["morning", "routine", "emails", "day", "start"],
        intent_tags  = ["productivity", "morning"],
    ),

    # ── Entertainment ─────────────────────────────────────────────────────────

    "entertainment": GoalTemplate(
        name        = "entertainment",
        description = "Open entertainment and media applications",
        steps = [
            "open youtube",
            "open spotify",
        ],
        aliases = [
            "entertainment mode",
            "open entertainment",
            "media session",
            "relax mode",
            "chill session",
            "watch videos",
            "streaming session",
            "open media apps",
        ],
        keywords     = ["entertainment", "media", "music", "videos", "relax",
                        "chill", "streaming", "watch"],
        intent_tags  = ["entertainment", "media"],
    ),

    # ── Communication ─────────────────────────────────────────────────────────

    "communication": GoalTemplate(
        name        = "communication",
        description = "Open communication and messaging tools",
        steps = [
            "open gmail",
            "open discord",
            "open slack",
        ],
        aliases = [
            "open communication tools",
            "communication setup",
            "messaging apps",
            "open messaging",
            "start communication",
        ],
        keywords     = ["communication", "messaging", "email", "chat", "slack",
                        "discord", "teams"],
        intent_tags  = ["communication"],
    ),

    # ── Browser session ───────────────────────────────────────────────────────

    "browser_session": GoalTemplate(
        name        = "browser_session",
        description = "Start a browser-focused research/browsing session",
        steps = [
            "open {favorite_browser}",
            "open google",
        ],
        aliases = [
            "open browser session",
            "start browser",
            "browser session",
            "start browsing",
            "open web",
            "go online",
        ],
        keywords     = ["browser", "browse", "web", "internet", "online"],
        intent_tags  = ["browser", "web"],
    ),

    # ── System tools ──────────────────────────────────────────────────────────

    "system_tools": GoalTemplate(
        name        = "system_tools",
        description = "Open common system utility tools",
        steps = [
            "open task manager",
            "open file explorer",
            "open terminal",
        ],
        aliases = [
            "open system tools",
            "system utilities",
            "open utilities",
            "system session",
            "admin tools",
        ],
        keywords     = ["system", "tools", "utilities", "admin", "terminal",
                        "explorer", "manager"],
        intent_tags  = ["system"],
    ),

    # ── Design / Creative ─────────────────────────────────────────────────────

    "design_workspace": GoalTemplate(
        name        = "design_workspace",
        description = "Open design and creative tools",
        steps = [
            "open figma",
            "open photoshop",
            "open {favorite_browser}",
        ],
        aliases = [
            "design workspace",
            "creative workspace",
            "design session",
            "open design tools",
            "creative session",
            "design setup",
        ],
        keywords     = ["design", "creative", "figma", "photoshop", "ui", "ux"],
        intent_tags  = ["design", "creative"],
    ),

    # ── Data Science ──────────────────────────────────────────────────────────

    "data_science": GoalTemplate(
        name        = "data_science",
        description = "Set up a data science / ML workspace",
        steps = [
            "open {favorite_editor}",
            "open {coding_folder}",
            "open jupyter",
            "search kaggle datasets",
        ],
        aliases = [
            "data science workspace",
            "data science session",
            "ml workspace",
            "machine learning session",
            "data analysis setup",
            "analytics workspace",
            "open jupyter",
            "start jupyter",
        ],
        keywords     = ["data", "science", "machine", "learning", "ml", "jupyter",
                        "analytics", "notebook", "kaggle"],
        intent_tags  = ["coding", "data_science"],
    ),
}


# ── Memory placeholder tokens ─────────────────────────────────────────────────
# These are the {placeholder} strings used in step templates.
# They map to MemoryEngine keys.

MEMORY_PLACEHOLDER_MAP: Dict[str, List[str]] = {
    "favorite_editor":  ["favorite_editor", "editor"],
    "coding_folder":    ["coding_folder", "my_coding_folder", "work_folder"],
    "favorite_browser": ["favorite_browser", "browser"],
    "music_app":        ["preferred_music_app", "music_app"],
    "topic":            [],    # dynamic — extracted from goal
}

# Fallback values when memory doesn't have the key
MEMORY_FALLBACKS: Dict[str, str] = {
    "favorite_editor":  "editor",
    "coding_folder":    "my coding folder",
    "favorite_browser": "browser",
    "music_app":        "spotify",
    "topic":            "",
}


# ══════════════════════════════════════════════════════════════════════════════
# GoalTemplateEngine
# ══════════════════════════════════════════════════════════════════════════════

class GoalTemplateEngine:
    """
    Semantic goal matching and expansion engine.

    Usage
    -----
        engine = GoalTemplateEngine(verbose=True)

        # Match + expand in one call
        steps, template_name = engine.match_and_expand(
            goal   = "setup coding workspace",
            memory = {"favorite_editor": "code", "coding_folder": "D:/Projects"}
        )
        # → (["open code", "open D:/Projects", "open github", "open stackoverflow"],
        #    "coding_workspace")

        # Fallback heuristic extraction (no template match)
        steps = engine.heuristic_expand("watch AI videos on youtube")
        # → ["watch AI videos on youtube"]  (single-step for parser)

    Matching strategy (in priority order)
    --------------------------------------
    1. Exact alias match          — full normalised phrase matches an alias
    2. Prefix alias match         — goal starts with an alias
    3. Keyword scoring            — count matching keyword tokens
    4. Fuzzy token overlap        — token set intersection / Jaccard score

    The highest-scoring template wins if its score exceeds the threshold.
    """

    _ALIAS_MATCH_SCORE    = 1.0
    _PREFIX_MATCH_SCORE   = 0.90
    _KEYWORD_BASE_SCORE   = 0.60
    _FUZZY_BASE_SCORE     = 0.50
    _MATCH_THRESHOLD      = 0.40   # minimum score to trigger template

    def __init__(
        self,
        templates: Optional[Dict[str, GoalTemplate]] = None,
        verbose:   bool = False,
    ) -> None:
        self.templates = templates or GOAL_TEMPLATES
        self.verbose   = verbose
        # Pre-compute normalised alias index for O(1) lookup
        self._alias_index: Dict[str, str] = {}   # normalised_alias → template_name
        self._build_alias_index()

    # ══════════════════════════════════════════════════════════════════════════
    # Public API
    # ══════════════════════════════════════════════════════════════════════════

    def match(self, goal: str) -> Tuple[Optional[GoalTemplate], float]:
        """
        Find the best matching template for *goal*.

        Returns:
            (template, score) where score is 0.0–1.0.
            Returns (None, 0.0) if no template exceeds the threshold.
        """
        norm = self._normalise(goal)
        best_template: Optional[GoalTemplate] = None
        best_score = 0.0

        # ── Strategy 1: Exact alias match ─────────────────────────────────────
        if norm in self._alias_index:
            tname = self._alias_index[norm]
            self._log(f"[TEMPLATES] Exact alias match: '{norm}' → '{tname}'")
            return self.templates[tname], self._ALIAS_MATCH_SCORE

        # ── Strategy 2: Prefix alias match ────────────────────────────────────
        for alias_norm, tname in self._alias_index.items():
            if norm.startswith(alias_norm) or alias_norm.startswith(norm):
                score = self._PREFIX_MATCH_SCORE
                if score > best_score:
                    best_score    = score
                    best_template = self.templates[tname]
                    self._log(
                        f"[TEMPLATES] Prefix match: '{norm}' ~ '{alias_norm}' → '{tname}' "
                        f"score={score:.2f}"
                    )

        if best_score >= self._MATCH_THRESHOLD:
            return best_template, best_score

        # ── Strategy 3: Keyword scoring ───────────────────────────────────────
        goal_tokens = set(self._tokenise(norm))
        for tname, template in self.templates.items():
            if not template.keywords:
                continue
            kw_set = set(template.keywords)
            hits   = len(goal_tokens & kw_set)
            if hits >= template.min_keyword_hits:
                score = self._KEYWORD_BASE_SCORE + 0.05 * hits
                if score > best_score:
                    best_score    = score
                    best_template = template
                    self._log(
                        f"[TEMPLATES] Keyword match: '{norm}' → '{tname}' "
                        f"hits={hits} score={score:.2f}"
                    )

        if best_score >= self._MATCH_THRESHOLD:
            return best_template, best_score

        # ── Strategy 4: Fuzzy token Jaccard score ─────────────────────────────
        for tname, template in self.templates.items():
            # Build a "full corpus" of tokens from aliases + keywords
            corpus_tokens: set = set()
            for alias in template.aliases:
                corpus_tokens.update(self._tokenise(self._normalise(alias)))
            corpus_tokens.update(template.keywords)

            if not corpus_tokens:
                continue

            intersection = goal_tokens & corpus_tokens
            union        = goal_tokens | corpus_tokens
            jaccard      = len(intersection) / len(union) if union else 0.0
            score        = self._FUZZY_BASE_SCORE * jaccard * 2.0   # scale up

            if score > best_score and score >= self._MATCH_THRESHOLD:
                best_score    = score
                best_template = template
                self._log(
                    f"[TEMPLATES] Fuzzy match: '{norm}' → '{tname}' "
                    f"jaccard={jaccard:.2f} score={score:.2f}"
                )

        return best_template, best_score

    def expand(
        self,
        template: GoalTemplate,
        memory:   Optional[Dict[str, Any]] = None,
        goal:     str = "",
    ) -> List[str]:
        """
        Expand a template into concrete sub-command strings.

        Resolves {placeholder} tokens against *memory*.
        Unresolved placeholders become their fallback string.

        Args:
            template: The GoalTemplate to expand.
            memory:   Dict of memory values (from MemoryEngine.inject_into_context).
            goal:     Original goal string (used to extract 'topic' placeholder).

        Returns:
            List of resolved sub-command strings, ready for AgentPlanner.
        """
        mem = memory or {}

        # Extract topic from goal (the non-template part)
        topic = self._extract_topic(goal, template)

        resolved: List[str] = []
        for step_tpl in template.steps:
            step = step_tpl

            # Resolve each {placeholder}
            placeholders = re.findall(r"\{(\w+)\}", step)
            for ph in placeholders:
                value = self._resolve_placeholder(ph, mem, topic)
                if value:
                    step = step.replace(f"{{{ph}}}", value)
                    self._log(f"[TEMPLATES] Injected {{{ph}}} = '{value}'")
                else:
                    # Remove placeholder from step so parser gets a clean verb
                    step = step.replace(f"{{{ph}}}", MEMORY_FALLBACKS.get(ph, ph))
                    self._log(f"[TEMPLATES] Placeholder {{{ph}}} unresolved → fallback")

            resolved.append(step.strip())

        self._log(
            f"[TEMPLATES] Expanded '{template.name}' → "
            f"{len(resolved)} step(s): {resolved}"
        )
        return resolved

    def match_and_expand(
        self,
        goal:   str,
        memory: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[str], Optional[str]]:
        """
        One-shot match + expand.

        Returns:
            (sub_commands, template_name)
            sub_commands is [] if no template matched.
            template_name is None if no match found.
        """
        template, score = self.match(goal)
        if template is None or score < self._MATCH_THRESHOLD:
            self._log(
                f"[TEMPLATES] No template matched '{goal}' "
                f"(best score={score:.2f} < threshold={self._MATCH_THRESHOLD})"
            )
            return [], None

        self._log(
            f"[TEMPLATES] Matched template '{template.name}' "
            f"(score={score:.2f}) for goal '{goal}'"
        )
        sub_cmds = self.expand(template, memory=memory, goal=goal)
        return sub_cmds, template.name

    def heuristic_expand(self, goal: str) -> List[str]:
        """
        Fallback: extract actionable sub-commands when no template matches.

        Strategies applied in order:
          1. Verb-object extraction: find "verb noun" pairs
          2. Conjunction splitting:  split on "and", "then", ","
          3. Action inference:       classify noun as app/website/search
          4. Whole-goal passthrough: return [goal] as single command

        Returns:
            List of sub-command strings (at least one element — the goal itself).
        """
        norm = goal.strip().lower()

        # ── Strategy A: conjunction split ─────────────────────────────────────
        _split_re = re.compile(
            r"\s*(?:,\s*|\bthen\b|\bafter\s+that\b|\bnext\b"
            r"|(?:\band\b\s*)(?=(?:open|search|find|launch|start|go|watch|check)\b))\s*",
            re.IGNORECASE,
        )
        parts = [p.strip() for p in _split_re.split(norm) if p.strip()]
        if len(parts) > 1:
            self._log(f"[TEMPLATES] Heuristic split into {len(parts)} parts: {parts}")
            return parts

        # ── Strategy B: verb-object extraction ───────────────────────────────
        extracted = self._extract_verb_objects(norm)
        if extracted:
            self._log(f"[TEMPLATES] Heuristic verb extraction: {extracted}")
            return extracted

        # ── Strategy C: action inference from nouns ───────────────────────────
        inferred = self._infer_from_nouns(norm)
        if inferred:
            self._log(f"[TEMPLATES] Heuristic noun inference: {inferred}")
            return inferred

        # ── Strategy D: pass through ──────────────────────────────────────────
        self._log(f"[TEMPLATES] Heuristic passthrough: [{goal}]")
        return [goal]

    # ══════════════════════════════════════════════════════════════════════════
    # Template management
    # ══════════════════════════════════════════════════════════════════════════

    def register_template(self, template: GoalTemplate) -> None:
        """Register a new template at runtime (e.g. from user-defined routines)."""
        self.templates[template.name] = template
        # Rebuild index
        for alias in template.aliases:
            norm_alias = self._normalise(alias)
            self._alias_index[norm_alias] = template.name

    def list_templates(self) -> List[GoalTemplate]:
        """Return all registered templates."""
        return list(self.templates.values())

    def search_templates(self, query: str) -> List[GoalTemplate]:
        """Return templates matching the query by name, tag, or keyword."""
        q = query.strip().lower()
        results = []
        for t in self.templates.values():
            if (q in t.name.lower()
                    or q in t.description.lower()
                    or q in t.intent_tags
                    or any(q in kw for kw in t.keywords)):
                results.append(t)
        return results

    # ══════════════════════════════════════════════════════════════════════════
    # Internals
    # ══════════════════════════════════════════════════════════════════════════

    def _build_alias_index(self) -> None:
        """Build normalised alias → template_name index."""
        self._alias_index = {}
        for tname, template in self.templates.items():
            for alias in template.aliases:
                norm = self._normalise(alias)
                self._alias_index[norm] = tname

    @staticmethod
    def _normalise(text: str) -> str:
        """Lower-case, collapse whitespace, strip punctuation."""
        text = text.strip().lower()
        text = re.sub(r"[^\w\s]", " ", text)
        text = re.sub(r"\s+", " ", text)
        return text.strip()

    @staticmethod
    def _tokenise(norm: str) -> List[str]:
        """Split normalised text into meaningful tokens."""
        _STOP = frozenset({
            "a", "an", "the", "my", "i", "me", "for", "to", "in", "on",
            "at", "of", "and", "or", "is", "are", "with", "some", "this",
            "that", "it", "its", "do", "be", "get", "up", "out",
        })
        return [t for t in norm.split() if t not in _STOP and len(t) > 1]

    def _resolve_placeholder(
        self,
        placeholder: str,
        memory: Dict[str, Any],
        topic: str = "",
    ) -> Optional[str]:
        """
        Resolve a {placeholder} string.

        Lookup order:
          1. Direct key in memory dict.
          2. Alternate keys from MEMORY_PLACEHOLDER_MAP.
          3. For 'topic', use extracted topic string.
          4. Return None → caller uses MEMORY_FALLBACKS.
        """
        if placeholder == "topic":
            return topic or None

        # Direct key
        if placeholder in memory and memory[placeholder]:
            return str(memory[placeholder])

        # Alternate keys
        for alt_key in MEMORY_PLACEHOLDER_MAP.get(placeholder, []):
            if alt_key in memory and memory[alt_key]:
                return str(memory[alt_key])

        return None

    @staticmethod
    def _extract_topic(goal: str, template: GoalTemplate) -> str:
        """
        Extract a 'topic' string from the goal by removing alias tokens.

        Example:
            goal     = "research latest ai news about transformers"
            template = research_ai_news
            → "transformers"
        """
        norm = GoalTemplateEngine._normalise(goal)
        # Try to remove the best alias from the goal
        best_alias = ""
        for alias in template.aliases:
            alias_norm = GoalTemplateEngine._normalise(alias)
            if norm.startswith(alias_norm) and len(alias_norm) > len(best_alias):
                best_alias = alias_norm

        if best_alias:
            remainder = norm[len(best_alias):].strip()
            # Strip leading "about", "on", "for", etc.
            remainder = re.sub(r"^(about|on|for|regarding|related to)\s+", "",
                               remainder).strip()
            return remainder

        return ""

    def _extract_verb_objects(self, norm: str) -> List[str]:
        """
        Extract verb-object pairs as sub-commands.

        Detects patterns like:
          "research AI and watch videos"  → ["research AI", "watch videos"]
        """
        _VERB_PREFIXES = (
            "open", "launch", "start", "search", "find", "watch",
            "check", "go to", "navigate", "visit", "close", "run",
            "research", "look up", "read",
        )
        results: List[str] = []
        for verb in _VERB_PREFIXES:
            pattern = re.compile(
                r"\b" + re.escape(verb) + r"\b\s+(\w[\w\s]*?)(?=\s+(?:"
                + "|".join(re.escape(v) for v in _VERB_PREFIXES)
                + r")\b|$)",
                re.IGNORECASE,
            )
            for m in pattern.finditer(norm):
                cmd = (verb + " " + m.group(1)).strip()
                if cmd not in results:
                    results.append(cmd)

        return results if len(results) > 1 else []

    def _infer_from_nouns(self, norm: str) -> List[str]:
        """
        Infer actionable commands from noun phrases.

        Maps well-known nouns to open/search commands:
          "ai news"    → "search ai news"
          "github"     → "open github"
        """
        _KNOWN_APPS = {
            "github", "vscode", "code", "notepad", "chrome", "edge",
            "firefox", "spotify", "discord", "slack", "teams", "zoom",
            "figma", "notion", "obsidian", "postman", "docker",
        }
        _KNOWN_SITES = {
            "youtube", "github", "stackoverflow", "google", "gmail",
            "reddit", "linkedin", "twitter", "instagram", "amazon",
        }

        tokens = set(norm.split())
        commands: List[str] = []

        for t in tokens:
            if t in _KNOWN_SITES:
                commands.append(f"open {t}")
            elif t in _KNOWN_APPS:
                commands.append(f"open {t}")

        # If there are search-related tokens, add a search step
        if any(kw in norm for kw in ("news", "tutorial", "guide", "docs",
                                      "documentation", "paper", "article")):
            commands.append(f"search {norm}")

        return commands

    def _log(self, msg: str) -> None:
        log.debug(msg)
        if self.verbose:
            print(msg)


# ══════════════════════════════════════════════════════════════════════════════
# Convenience singleton
# ══════════════════════════════════════════════════════════════════════════════

#: Default global GoalTemplateEngine instance (non-verbose).
#: Import and use directly:
#:     from core.goal_templates import TEMPLATE_ENGINE
TEMPLATE_ENGINE = GoalTemplateEngine(verbose=False)
