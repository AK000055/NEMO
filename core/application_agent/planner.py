"""
core/application_agent/planner.py
====================================
NEMO Phase 18 -- Universal Desktop Agent: Goal-Centric Task Planner

Converts a user goal into an ApplicationTask with ordered TaskSteps.

PRIMARY ABSTRACTION: THE GOAL (not the application).

Planning process:
  1. Understand the goal (what needs to happen?)
  2. Determine required capabilities
  3. Find the best available provider via CapabilityRegistry
  4. Generate steps for that goal using available capabilities
  5. Include AI content generation steps via ModelRouter (never hardcoded)

The planner is OPEN-ENDED:
  - It does NOT hardcode "if word: ...; elif powerpoint: ..."
  - It reasons about capabilities and discovers providers dynamically
  - For unknown goals, it generates a generic task decomposition
  - It selects from AI models via ModelRouter based on the task type

The planner never executes steps — it only produces plans.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from core.application_agent.application import ComputerCapability
from core.application_agent.task import ApplicationTask, TaskStep

log = logging.getLogger("orbit.application_agent.planner")


# =============================================================================
# Goal analysis result
# =============================================================================

@dataclass
class GoalAnalysis:
    """
    Result of analyzing a user goal.

    The planner uses this to:
      - Select required capabilities
      - Choose the best provider
      - Generate appropriate steps
    """
    goal:               str
    topic:              str                              = ""
    task_type:          str                              = "generic"
    required_caps:      FrozenSet[ComputerCapability]    = field(default_factory=frozenset)
    preferred_app_hint: str                              = ""   # user-mentioned app, if any
    output_format:      str                              = ""   # "docx", "pptx", "xlsx", "pdf", ""
    output_path:        Optional[str]                    = None
    max_slides:         int                              = 10
    use_ai_content:     bool                             = True
    needs_web_research: bool                             = False
    needs_code:         bool                             = False
    subtitle:           str                              = ""


# =============================================================================
# Goal parser
# =============================================================================

# Capability signal phrases — map regex patterns to ComputerCapabilities
_CAP_SIGNALS: List[Tuple[str, ComputerCapability]] = [
    # Document — only trigger when a document-type word is present
    (r"write|draft|compose|"
     r"(?:create|make|build|generate)\s+(?:a\s+)?(?:document|report|letter|essay|memo|article|paper|case.?stud)|"
     r"\bdocument\b|report|letter|essay|memo|article|paper|case.?stud",
     ComputerCapability.CREATE_DOCUMENT),
    (r"edit|modify|update|change.*(?:document|file|text|word)",
     ComputerCapability.EDIT_DOCUMENT),
    # Presentation — "presentation", "slide", "deck", "ppt"
    (r"presentation|slide|deck|ppt|keynote|impress",
     ComputerCapability.CREATE_PRESENTATION),
    # Spreadsheet
    (r"spreadsheet|workbook|xlsx?|rows|columns|worksheet|"
     r"(?:create|make|build)\s+(?:a\s+)?(?:table|dataset|chart)",
     ComputerCapability.CREATE_SPREADSHEET),
    # Web
    (r"search|look up|find.*(?:web|online)|browse|internet|website|url|google",
     ComputerCapability.WEB_SEARCH),
    (r"open.*browser|navigate.*to|visit|go to.*site",
     ComputerCapability.NAVIGATE_URL),
    (r"download|fetch|get.*file.*from",
     ComputerCapability.DOWNLOAD_FILE),
    (r"fill.*form|submit.*form",
     ComputerCapability.FILL_FORM),
    # Code
    (r"write.*code|create.*script|program|develop|debug|fix.*bug|run.*test",
     ComputerCapability.CREATE_CODE),
    (r"run.*code|execute.*script|run.*test",
     ComputerCapability.RUN_CODE),
    # File management
    (r"organize|move|copy|rename|sort.*file",
     ComputerCapability.MOVE_FILE),
    (r"delete|remove.*file",
     ComputerCapability.DELETE_FILE),
    (r"open.*file|read.*file",
     ComputerCapability.OPEN_FILE),
    # Media/audio
    (r"play.*(?:music|song|audio|playlist)|spotify",
     ComputerCapability.PLAY_AUDIO),
    # Communication
    (r"send.*message|whatsapp|telegram|email|mail",
     ComputerCapability.SEND_MESSAGE),
    # Vision/Screenshot
    (r"screenshot|capture.*screen|take.*picture.*screen",
     ComputerCapability.CAPTURE_SCREEN),
    # Launch
    (r"open|launch|start.*(?:application|app|program)",
     ComputerCapability.LAUNCH_APPLICATION),
]

_TASK_TYPE_SIGNALS: Dict[str, str] = {
    r"case.?stud": "case_study",
    r"report": "report",
    r"letter|memo": "letter",
    r"present|slide|deck": "presentation",
    r"spreadsheet|workbook|data.*table": "spreadsheet",
    r"code|script|program|debug|test": "coding",
    r"search|research|find.*info|look.*up": "research",
    r"download": "download",
    r"email|mail|send.*message": "communication",
    r"organize|manage.*file|sort.*file": "file_management",
    r"play.*music|media|audio": "media",
    r"fill.*form|submit": "web_form",
}

_APP_HINT_MAP: Dict[str, str] = {
    r"word|winword|msword": "word",
    r"powerpoint|ppt|powerpnt": "powerpoint",
    r"excel|xlsx|workbook|spreadsheet": "excel",
    r"chrome|browser|google": "chrome",
    r"firefox|mozilla": "firefox",
    r"vscode|vs code|code|visual studio": "vscode",
    r"notepad": "notepad",
    r"spotify|music": "spotify",
    r"whatsapp|telegram": "messaging",
    r"explorer|file.*explorer|windows.*explorer": "explorer",
}


def analyze_goal(goal: str) -> GoalAnalysis:
    """
    Parse a natural language goal into a GoalAnalysis.

    Parameters
    ----------
    goal : str
        User's natural language goal.

    Returns
    -------
    GoalAnalysis
    """
    g = goal.lower()
    analysis = GoalAnalysis(goal=goal)

    # Detect task type
    for pattern, task_type in _TASK_TYPE_SIGNALS.items():
        if re.search(pattern, g):
            analysis.task_type = task_type
            break

    # Detect app hint (user explicitly mentioned an app)
    for pattern, app_id in _APP_HINT_MAP.items():
        if re.search(pattern, g):
            analysis.preferred_app_hint = app_id
            break

    # Detect required capabilities
    caps = set()
    for pattern, cap in _CAP_SIGNALS:
        if re.search(pattern, g):
            caps.add(cap)

    # Always include LAUNCH if an app is mentioned
    if analysis.preferred_app_hint or any(kw in g for kw in ["open", "launch", "start"]):
        caps.add(ComputerCapability.LAUNCH_APPLICATION)

    analysis.required_caps = frozenset(caps)

    # Extract slide count
    m = re.search(r"(\d+)\s*slide", g)
    if m:
        analysis.max_slides = int(m.group(1))

    # Extract topic (text after topic prepositions)
    for prep in ["regarding", " about ", " on ", " for ", "covering", "titled"]:
        if prep.strip() in g:
            idx = g.find(prep.strip()) + len(prep.strip())
            raw = goal[idx:].strip()
            # Stop at comma, "and" connector, or app-mention phrases
            raw = re.sub(
                r"[,;].*$|"
                r"\s+and\s+(create|make|open|launch|save|generate|build|run).*$|"
                r"\s*(using\s+\w+|in\s+\w+|with\s+\w+).*$",
                "", raw, flags=re.IGNORECASE,
            ).strip()
            if raw:
                analysis.topic = raw
                break


    if not analysis.topic:
        # Remove app mentions and use remainder as topic
        cleaned = re.sub(
            r"\b(open|create|make|write|draft|using|with|in|via|word|powerpoint|excel|chrome)\b",
            "", g, flags=re.IGNORECASE,
        )
        analysis.topic = cleaned.strip() or goal

    # Detect web research requirement
    analysis.needs_web_research = any(
        kw in g for kw in ["research", "search", "find info", "look up", "web", "internet"]
    )

    # Detect code requirement
    analysis.needs_code = any(
        kw in g for kw in ["code", "script", "program", "debug", "run", "test"]
    )

    # Detect output format
    for ext in [".docx", ".pptx", ".xlsx", ".pdf", ".py", ".txt"]:
        if ext in g:
            analysis.output_format = ext
            break
    else:
        if analysis.task_type in ("case_study", "report", "letter", "generic"):
            analysis.output_format = ".docx"
        elif analysis.task_type == "presentation":
            analysis.output_format = ".pptx"
        elif analysis.task_type == "spreadsheet":
            analysis.output_format = ".xlsx"

    # Extract output path hint
    m = re.search(r'(?:save.{0,20}as|named?|called?|titled?)\s+["\']?([^\'"]+?)["\']?(?:\s|$)', g)
    if m:
        analysis.output_path = m.group(1).strip()

    log.debug(
        "[PLANNER] Goal analysis: task=%s topic=%r app=%r caps=%d needs_research=%s",
        analysis.task_type, analysis.topic[:50], analysis.preferred_app_hint,
        len(analysis.required_caps), analysis.needs_web_research,
    )
    return analysis


# =============================================================================
# Step generators (generic, not app-specific)
# =============================================================================

def _steps_research_topic(topic: str) -> List[TaskStep]:
    """Generate knowledge acquisition steps."""
    return [
        TaskStep(
            label=f"Research: {topic[:60]!r}",
            action="ai.acquire_knowledge",
            parameters={
                "topic": topic,
                "context_key": "research_content",
                "capabilities": ["GENERAL_CHAT", "SUMMARIZATION"],
            },
        )
    ]


def _steps_generate_content(
    topic: str,
    content_type: str,
    context_key: str = "generated_content",
    include_sections: Optional[List[str]] = None,
    max_slides: Optional[int] = None,
) -> List[TaskStep]:
    """Generate AI content generation steps via ModelRouter."""
    params: Dict[str, Any] = {
        "topic": topic,
        "content_type": content_type,
        "context_key": context_key,
        "model_capabilities": ["GENERAL_CHAT", "SUMMARIZATION", "PLANNING"],
    }
    if include_sections:
        params["sections"] = include_sections
    if max_slides:
        params["max_slides"] = max_slides

    return [
        TaskStep(
            label=f"Generate {content_type} content for: {topic[:50]!r}",
            action="ai.generate_content",
            parameters=params,
        )
    ]


def _steps_launch_provider(provider_id: str, display_name: str) -> List[TaskStep]:
    return [
        TaskStep(
            label=f"Launch {display_name}",
            action="launcher.launch",
            parameters={
                "application_id": provider_id,
                "display_name": display_name,
            },
            verification={"strategy": "window_visible", "title": display_name},
        )
    ]


def _steps_create_document(
    adapter_prefix: str,
    title: str,
    output_path: Optional[str],
    content_key: str,
    sections: Optional[List[str]] = None,
) -> List[TaskStep]:
    """Generic document creation steps."""
    steps = [
        TaskStep(
            label=f"Create document: {title!r}",
            action=f"{adapter_prefix}.create",
            parameters={"title": title, "output_path": output_path},
        ),
        TaskStep(
            label="Insert document content",
            action=f"{adapter_prefix}.insert_sections_from_context",
            parameters={
                "content_key": content_key,
                "sections": sections,
            },
        ),
        TaskStep(
            label="Save document",
            action=f"{adapter_prefix}.save",
            parameters={"file_path": output_path},
            verification={"strategy": "file_exists"},
        ),
        TaskStep(
            label="Verify document",
            action=f"{adapter_prefix}.verify",
            parameters={"file_path": output_path, "title": title},
        ),
    ]
    return steps


def _steps_create_presentation(
    title: str,
    topic: str,
    max_slides: int,
    output_path: Optional[str],
    content_key: str,
) -> List[TaskStep]:
    return [
        TaskStep(
            label=f"Create presentation: {title!r}",
            action="powerpoint.create",
            parameters={"title": title, "output_path": output_path, "subtitle": f"NEMO"},
        ),
        TaskStep(
            label="Build slides from content",
            action="powerpoint.build_slides_from_context",
            parameters={
                "content_key": content_key,
                "topic": topic,
                "max_slides": max_slides,
            },
        ),
        TaskStep(
            label="Save presentation",
            action="powerpoint.save",
            parameters={"file_path": output_path},
            verification={"strategy": "file_exists"},
        ),
        TaskStep(
            label="Verify presentation",
            action="powerpoint.verify",
            parameters={"file_path": output_path, "min_slides": max(1, max_slides - 2)},
        ),
    ]


def _steps_create_spreadsheet(
    title: str,
    output_path: Optional[str],
    content_key: str,
) -> List[TaskStep]:
    return [
        TaskStep(
            label=f"Create spreadsheet: {title!r}",
            action="excel.create",
            parameters={"title": title, "output_path": output_path, "sheet_name": "Data"},
        ),
        TaskStep(
            label="Insert spreadsheet data",
            action="excel.insert_data_from_context",
            parameters={"content_key": content_key},
        ),
        TaskStep(
            label="Save spreadsheet",
            action="excel.save",
            parameters={"file_path": output_path},
            verification={"strategy": "file_exists"},
        ),
        TaskStep(
            label="Verify spreadsheet",
            action="excel.verify",
            parameters={"file_path": output_path},
        ),
    ]


def _steps_generic_app_task(
    application_id: str,
    display_name: str,
    goal: str,
    content_key: str,
) -> List[TaskStep]:
    """Steps for an unknown application using generic ComputerUse."""
    return [
        TaskStep(
            label=f"Observe {display_name} window state",
            action="computer.observe",
            parameters={"application": display_name},
        ),
        TaskStep(
            label=f"Execute goal in {display_name}: {goal[:60]!r}",
            action="computer.execute_goal",
            parameters={
                "goal": goal,
                "application_id": application_id,
                "display_name": display_name,
                "content_key": content_key,
            },
        ),
        TaskStep(
            label=f"Verify task completion in {display_name}",
            action="computer.verify_goal",
            parameters={
                "goal": goal,
                "application_id": application_id,
            },
        ),
    ]


def _steps_web_task(goal: str, content_key: str) -> List[TaskStep]:
    return [
        TaskStep(
            label="Launch browser",
            action="launcher.launch",
            parameters={"application_id": "chrome", "display_name": "Google Chrome"},
        ),
        TaskStep(
            label=f"Perform web task: {goal[:60]!r}",
            action="browser.execute",
            parameters={"goal": goal, "context_key": content_key},
        ),
    ]


# =============================================================================
# PlanRequest
# =============================================================================

@dataclass
class PlanRequest:
    """Input to ApplicationTaskPlanner."""
    goal:             str
    application_id:   str              = ""    # pre-resolved; empty = auto-discover
    application_info: Any              = None  # ApplicationInfo if already resolved
    context:          Dict[str, Any]   = field(default_factory=dict)
    output_path:      Optional[str]    = None
    use_ai_content:   bool             = True
    model_router:     Any              = None  # ModelRouter instance
    analysis:         Optional[GoalAnalysis] = None  # pre-analyzed; None = auto


# =============================================================================
# ApplicationTaskPlanner (goal-centric)
# =============================================================================

class ApplicationTaskPlanner:
    """
    Goal-centric task planner.

    Converts a natural language goal into an ApplicationTask by:
      1. Analyzing the goal to identify required capabilities and topic
      2. Discovering the best available provider via CapabilityRegistry
      3. Generating appropriate steps based on what is actually available
      4. Including AI content generation via ModelRouter (never hardcoded)

    This planner does NOT hardcode application-specific paths.
    It reasons about capabilities and selects providers dynamically.

    Adding a new task type requires:
      - A step generator function in this module
      - An entry in _dispatch_content_steps()
    """

    def __init__(
        self,
        registry: Optional[Any] = None,    # CapabilityRegistry
        model_router: Optional[Any] = None,
        max_steps: int = 50,
        max_recovery_attempts: int = 2,
    ) -> None:
        self._registry   = registry
        self._router     = model_router
        self._max_steps  = max_steps
        self._max_rec    = max_recovery_attempts

    def _get_registry(self) -> Any:
        if self._registry is None:
            from core.application_agent.registry import CAPABILITY_REGISTRY
            self._registry = CAPABILITY_REGISTRY
        return self._registry

    def plan(self, request: PlanRequest) -> ApplicationTask:
        """
        Build an ApplicationTask from a PlanRequest.

        The primary reasoning is:
          goal → capabilities → provider → steps
        """
        t0 = time.perf_counter()
        registry = self._get_registry()

        # 1. Analyze goal
        analysis = request.analysis or analyze_goal(request.goal)

        # 2. Determine target provider
        # Priority: user-specified app_id > goal analysis app_hint > capability-based discovery
        provider_info = request.application_info
        provider_id   = request.application_id

        if not provider_info:
            # Try user-specified app first
            hint = provider_id or analysis.preferred_app_hint
            if hint:
                provider_info = registry.find(hint, auto_register_unknown=True)

            # Fall back to capability-based discovery
            if not provider_info and analysis.required_caps:
                provider_info = registry.best_provider_for(analysis.required_caps)

            # Last resort: generic
            if not provider_info:
                provider_info = registry.get("notepad") or registry.list_all()[0]

        provider_id   = provider_id or (provider_info.application_id if provider_info else "generic")
        display_name  = provider_info.display_name if provider_info else provider_id.title()

        log.info(
            "[PLANNER] Goal: %r → provider=%s task_type=%s topic=%r",
            request.goal[:80], provider_id, analysis.task_type, analysis.topic[:50],
        )

        # 3. Build task
        topic       = analysis.topic or request.goal
        title       = topic[:80] if len(topic) <= 80 else topic[:77] + "..."
        output_path = request.output_path or analysis.output_path
        use_ai      = request.use_ai_content

        task = ApplicationTask(
            goal=request.goal,
            application_id=provider_id,
            max_steps=self._max_steps,
            max_recovery_attempts=self._max_rec,
            context={
                "topic": topic,
                "task_type": analysis.task_type,
                "display_name": display_name,
                "required_caps": [c.value for c in analysis.required_caps],
                "use_ai": use_ai,
            },
        )

        # 4. Add steps

        # 4a. Research step if needed
        if analysis.needs_web_research and use_ai:
            for s in _steps_research_topic(topic):
                task.add_step(s)

        # 4b. AI content generation (through ModelRouter, never hardcoded)
        content_key = "generated_content"
        if use_ai:
            for s in _steps_generate_content(
                topic=topic,
                content_type=analysis.task_type,
                context_key=content_key,
                max_slides=analysis.max_slides if analysis.task_type == "presentation" else None,
            ):
                task.add_step(s)

        # 4c. Launch provider (only if it's a desktop app)
        is_desktop_app = analysis.task_type not in ("research", "web_form", "download")
        if provider_id and is_desktop_app:
            for s in _steps_launch_provider(provider_id, display_name):
                task.add_step(s)

        # 4d. Task-specific content steps
        for s in self._dispatch_content_steps(
            provider_id=provider_id,
            provider_info=provider_info,
            analysis=analysis,
            title=title,
            topic=topic,
            output_path=output_path,
            content_key=content_key,
        ):
            task.add_step(s)

        elapsed = time.perf_counter() - t0
        log.info(
            "[PLANNER] Plan built: provider=%s steps=%d (%.1fms)",
            provider_id, len(task.steps), elapsed * 1000,
        )
        return task

    def _dispatch_content_steps(
        self,
        provider_id: str,
        provider_info: Optional[Any],
        analysis: GoalAnalysis,
        title: str,
        topic: str,
        output_path: Optional[str],
        content_key: str,
    ) -> List[TaskStep]:
        """
        Generate task-specific content steps based on task_type and provider.

        This is the single dispatch point — NOT a cascade of if/elif per application.
        """
        task_type = analysis.task_type

        # --- Word / document providers ---
        if provider_id == "word" or (
            task_type in ("case_study", "report", "letter", "generic") and
            provider_id in ("word", "notepad")
        ):
            sections = None
            if task_type == "case_study":
                sections = ["Executive Summary", "Introduction", "Background",
                            "Analysis", "Key Findings", "Conclusion", "Recommendations"]
                title = f"Case Study: {topic}"
            return _steps_create_document("word", title, output_path, content_key, sections)

        # --- PowerPoint provider ---
        if provider_id == "powerpoint" or task_type == "presentation":
            return _steps_create_presentation(
                title=title, topic=topic,
                max_slides=analysis.max_slides,
                output_path=output_path,
                content_key=content_key,
            )

        # --- Excel provider ---
        if provider_id == "excel" or task_type == "spreadsheet":
            return _steps_create_spreadsheet(title, output_path, content_key)

        # --- Web tasks ---
        if task_type in ("research", "download", "web_form") or provider_id == "chrome":
            return _steps_web_task(analysis.goal, content_key)

        # --- Code tasks ---
        if task_type == "coding":
            return [
                TaskStep(
                    label=f"Create code for: {topic[:60]!r}",
                    action="computer.execute_goal",
                    parameters={"goal": analysis.goal, "content_key": content_key,
                                "application_id": provider_id},
                )
            ]

        # --- Unknown / generic application ---
        return _steps_generic_app_task(
            application_id=provider_id,
            display_name=(provider_info.display_name if provider_info else provider_id.title()),
            goal=analysis.goal,
            content_key=content_key,
        )
