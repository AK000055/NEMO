"""
ORBIT — core/llm_engine.py
===========================
LLM intelligence layer — two capabilities:

  1. refine_goal(input)     → str   — converts vague text → precise planner goal
  2. plan_workflow(input)   → list  — converts natural language → executable steps

Pipeline position
-----------------
  User input
    → LLMEngine.plan_workflow()    ← PRIMARY: structured JSON workflow (new)
        success → skip AgentPlanner entirely, go straight to execution
        failure/unavailable → fall through to:
    → LLMEngine.refine_goal()      ← refine vague text (existing)
    → AgentPlanner.plan()          ← rule-based planner
    → NLPWorkflowParser            ← last-resort fallback

Design principles
-----------------
  * Fully optional — system works identically when LLM is unavailable.
  * Never crashes the host process (all exceptions caught internally).
  * Zero side-effects on AgentPlanner, ToolRegistry, or any module.
  * Uses the official OpenAI Python SDK (pip install openai).
  * All JSON output is validated against the ToolRegistry before use.

Availability conditions
-----------------------
  LLMEngine.is_available() returns True only when ALL of:
    1. openai package is installed
    2. OPENAI_API_KEY environment variable is set (non-empty)

Environment
-----------
  Set your key in orbit/.env:
      OPENAI_API_KEY=sk-...
  Or export it directly:
      set OPENAI_API_KEY=sk-...       (Windows CMD)
      $env:OPENAI_API_KEY="sk-..."   (PowerShell)

Usage
-----
    from core.llm_engine import LLMEngine

    llm = LLMEngine(verbose=True)
    steps = llm.plan_workflow("search AI news and open youtube")
    # → [
    #     {"module": "browser", "action": "google_search",
    #      "params": {"query": "AI news"}, "label": "Google search: AI news"},
    #     {"module": "browser", "action": "open_website",
    #      "params": {"url": "https://youtube.com"}, "label": "Open YouTube"},
    #   ]
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

# ── Soft import — LLMEngine degrades gracefully if openai is absent ───────────
try:
    from openai import OpenAI
    _OPENAI_AVAILABLE = True
except ImportError:
    OpenAI = None          # type: ignore[assignment,misc]
    _OPENAI_AVAILABLE = False

# ── Type aliases ──────────────────────────────────────────────────────────────
Step     = Dict[str, Any]
Workflow = List[Step]


# ── Prompt templates ──────────────────────────────────────────────────────────

# Goal refinement prompt (existing — unchanged)
_REFINE_SYSTEM_PROMPT = (
    "You convert vague user commands into clear, short, executable goals "
    "for an AI desktop assistant. "
    "The assistant can: search the web, open websites, open applications, "
    "manage browser tabs, create/delete/move files, shutdown or restart the system. "
    "Rules:\n"
    "- Return ONLY the improved command, nothing else.\n"
    "- Keep it short and actionable (max 15 words).\n"
    "- Use plain English — no JSON, no bullet points.\n"
    "- If the input is already clear and specific, return it unchanged.\n"
    "- Never add explanations or apologies."
)

_REFINE_USER_TEMPLATE = 'User input: "{input}"\n\nReturn ONLY the improved command.'

# Workflow planning prompt (new)
_PLAN_SYSTEM_TEMPLATE = """\
You are ORBIT's task planner. Convert a natural-language command into a structured \
JSON workflow that ORBIT will execute.

AVAILABLE TOOLS
---------------
{tool_list}

OUTPUT FORMAT
-------------
Return ONLY a JSON object — no markdown, no explanation, no code fences.
Schema:
{{
  "steps": [
    {{
      "tool":   "<tool_name>",
      "params": {{ <param_name>: <value>, ... }},
      "label":  "<short human description>"
    }}
  ]
}}

RULES
-----
1. Use ONLY the tools listed above — never invent tool names.
2. Every required parameter must be present and correctly typed.
3. NEVER emit shell commands, arbitrary code, or system-level operations \
   that are not in the tool list.
4. For CRITICAL risk tools (shutdown, restart), require explicit user intent \
   — if uncertain, omit the step.
5. If the request is ambiguous or cannot be mapped to known tools, \
   return: {{"steps": []}}
6. Multi-step requests → multiple steps in order.
7. "open <website>" with a recognised site name → use open_website with \
   the full URL (e.g. "open youtube" → url: "https://youtube.com").
8. Application names → use open_application with the app_name exactly \
   as the user said it (e.g. "open notepad" → app_name: "notepad").
"""

_PLAN_USER_TEMPLATE = 'Command: "{command}"\n\nReturn ONLY the JSON workflow.'

# Prefixes that are already direct enough — skip LLM for goal refinement
_DIRECT_PREFIXES = (
    "open ", "search ", "find ", "close ", "new tab", "create ",
    "delete ", "move ", "list ", "shutdown", "restart", "sleep",
    "go to ", "navigate ", "visit ", "launch ", "start ",
    # Context Engine queries — already precise, no LLM rewriting needed
    "what am i", "what have i", "what should i", "what project",
    "what are you doing", "current activity", "current project",
    "active project", "summarize context", "summarize my",
    "context summary", "recent actions", "recent commands",
    "show history", "continue my work", "continue working",
    "resume my work", "resume work", "resume", "keep working",
    "suggest next", "next steps", "what next", "what can i do",
    "what to do", "recommendations", "detect project",
)


# ── Allowed tool name → (module, action) map (populated at import from registry)
# This is rebuilt each time _build_tool_schema is called so it stays in sync.
def _build_tool_schema(registry: Any) -> str:
    """
    Render the registry tool list as a compact text block for the system prompt.
    """
    lines: List[str] = []
    for tool in registry.list_tools():
        req  = ", ".join(
            f"{p.name}: {p.type} (required)"  for p in tool.params if p.required
        )
        opt  = ", ".join(
            f"{p.name}: {p.type} (optional, default={p.default!r})"
            for p in tool.params if not p.required
        )
        param_str = " | ".join(filter(None, [req, opt])) or "no params"
        risk_flag = f" [RISK: {tool.risk.value}]" if tool.risk.value != "SAFE" else ""
        lines.append(
            f"- {tool.name}{risk_flag}: {tool.description}\n"
            f"    module={tool.module}, action={tool.action}\n"
            f"    params: {param_str}"
        )
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════════════════════
class LLMEngine:
    """
    Optional LLM intelligence layer for ORBIT.

    Two public methods:
      plan_workflow(command, registry) → list of validated step dicts
      refine_goal(user_input)          → refined goal string

    The engine is a complete no-op when OpenAI is not installed or no API key
    is configured — the caller receives None / [] and the rule-based pipeline
    proceeds unchanged.
    """

    def __init__(self, model: str = "gpt-4.1-mini", verbose: bool = False) -> None:
        """
        Args:
            model:   OpenAI chat model (default: gpt-4.1-mini).
            verbose: Print [LLM] debug lines when True.
        """
        self.model   = model
        self.verbose = verbose
        self._client: Optional[OpenAI] = None   # lazy-initialised

        if _OPENAI_AVAILABLE and self._api_key():
            try:
                self._client = OpenAI(api_key=self._api_key())
                if self.verbose:
                    print(f"[LLM] Client ready  model={self.model}")
            except Exception as exc:
                if self.verbose:
                    print(f"[LLM] Init failed: {exc}")
                self._client = None

    # ── Public API ────────────────────────────────────────────────────────────

    def is_available(self) -> bool:
        """Return True when the LLM is ready to accept requests."""
        return self._client is not None

    # ── Primary: full workflow planning ───────────────────────────────────────

    def plan_workflow(
        self,
        command: str,
        registry: Any,
        max_retries: int = 2,
    ) -> Optional[Workflow]:
        """
        Convert a natural-language command into a validated executable workflow.

        Args:
            command:     User command (already reference-resolved).
            registry:    ORBIT ToolRegistry instance (for schema + validation).
            max_retries: API call attempts on transient errors (default 2).

        Returns:
            List of step dicts ready for TaskAutomationEngine.run(), or None
            if the LLM is unavailable, returns an empty plan, or validation
            fails completely.

        Each step dict:
            {
                "module": str,   # e.g. "browser"
                "action": str,   # e.g. "google_search"
                "params": dict,  # e.g. {"query": "AI news"}
                "label":  str,   # human-readable description
                "meta":   {"source": "llm", "tool": str}
            }
        """
        if not self.is_available():
            return None

        if not command or not command.strip():
            return None

        tool_schema = _build_tool_schema(registry)
        system_msg  = _PLAN_SYSTEM_TEMPLATE.format(tool_list=tool_schema)
        user_msg    = _PLAN_USER_TEMPLATE.format(command=command.strip())

        if self.verbose:
            print(f"[LLM] Generating workflow for: {command!r}")

        raw_json: Optional[str] = None

        for attempt in range(1, max_retries + 1):
            try:
                response = self._client.chat.completions.create(  # type: ignore[union-attr]
                    model   = self.model,
                    messages = [
                        {"role": "system", "content": system_msg},
                        {"role": "user",   "content": user_msg},
                    ],
                    max_tokens       = 800,
                    temperature      = 0.0,   # deterministic — we want reliable JSON
                    response_format  = {"type": "json_object"},
                )
                raw_json = response.choices[0].message.content
                break   # success
            except Exception as exc:
                if self.verbose:
                    print(f"[LLM] API error (attempt {attempt}): {exc}")
                if attempt == max_retries:
                    return None

        if not raw_json:
            return None

        # ── Parse JSON ────────────────────────────────────────────────────────
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            if self.verbose:
                print(f"[LLM] JSON parse error: {exc}\nRaw: {raw_json[:200]}")
            return None

        # Guard: top-level must be a dict (not null / [] / true / etc.)
        if not isinstance(parsed, dict):
            if self.verbose:
                print(f"[LLM] Response is not a JSON object (got {type(parsed).__name__}) — skipping.")
            return None

        raw_steps = parsed.get("steps", [])
        if not isinstance(raw_steps, list) or not raw_steps:
            if self.verbose:
                print("[LLM] Empty or malformed steps list — skipping LLM plan.")
            return None

        # ── Validate each step against registry ───────────────────────────────
        validated: Workflow = []
        for i, step in enumerate(raw_steps, 1):
            result = self._validate_step(step, registry, i)
            if result is not None:
                validated.append(result)
            else:
                if self.verbose:
                    print(f"[LLM] Step {i} failed validation — skipped: {step}")

        if not validated:
            if self.verbose:
                print("[LLM] No steps passed validation — falling back to planner.")
            return None

        if self.verbose:
            tools = [s["action"] for s in validated]
            print(f"[LLM] Workflow validated — {len(validated)} step(s): {tools}")

        return validated

    def _validate_step(
        self, step: Dict[str, Any], registry: Any, idx: int
    ) -> Optional[Step]:
        """
        Validate one raw LLM step dict against the ToolRegistry.

        Returns a cleaned step dict, or None if invalid.
        """
        if not isinstance(step, dict):
            return None

        # Guard: tool name must be a non-empty string (not null / int / etc.)
        raw_tool = step.get("tool")
        if not isinstance(raw_tool, str) or not raw_tool.strip():
            if self.verbose:
                print(f"[LLM][VALIDATE] Tool field missing or non-string: {raw_tool!r}")
            return None
        tool_name = raw_tool.strip()

        # Look up tool in registry
        tool = registry.get_tool(tool_name)
        if tool is None:
            if self.verbose:
                print(f"[LLM][VALIDATE] Unknown tool: {tool_name!r}")
            return None

        params = step.get("params", {}) or {}
        if not isinstance(params, dict):
            params = {}

        # Validate params
        ok, errors = registry.validate_parameters(tool_name, params)
        if not ok:
            if self.verbose:
                print(f"[LLM][VALIDATE] Param errors for {tool_name!r}: {errors}")
            # Hard-fail on any required-param problem:
            #   - "Missing required parameter: 'x'"  (param absent)
            #   - "Parameter 'x': expected str, got None"  (null value)
            hard_fail = [
                e for e in errors
                if "Missing required" in e or "got None" in e
            ]
            if hard_fail:
                return None   # required param absent or null → reject step


        label = str(step.get("label", f"Step {idx}: {tool.action}")).strip()

        return {
            "module": tool.module,
            "action": tool.action,
            "params": params,
            "label":  label,
            "meta":   {
                "source":     "llm",
                "tool":       tool_name,
                "confidence": 1.0,
            },
        }

    # ── Secondary: goal refinement (existing behaviour — unchanged) ────────────

    def refine_goal(self, user_input: str) -> Optional[str]:
        """
        Convert a vague command into a precise, planner-ready goal string.

        Returns refined string, or None (caller uses original).
        """
        if not self.is_available():
            return None

        if not user_input or not user_input.strip():
            return None

        # Skip LLM for commands that are already clear and direct
        norm = user_input.strip().lower()
        if any(norm.startswith(p) for p in _DIRECT_PREFIXES):
            if self.verbose:
                print("[LLM] Input already direct — skipping refinement.")
            return None

        try:
            response = self._client.chat.completions.create(  # type: ignore[union-attr]
                model   = self.model,
                messages = [
                    {"role": "system", "content": _REFINE_SYSTEM_PROMPT},
                    {"role": "user",   "content": _REFINE_USER_TEMPLATE.format(
                        input=user_input.strip()
                    )},
                ],
                max_tokens  = 60,
                temperature = 0.2,
            )

            refined = response.choices[0].message.content
            if refined:
                refined = refined.strip().strip('"').strip("'")

            if not refined:
                return None

            if self.verbose:
                print(f'[LLM] refined: "{refined}"')

            return refined

        except Exception as exc:
            if self.verbose:
                print(f"[LLM] refine_goal failed: {exc}")
            return None

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _api_key() -> Optional[str]:
        """Return the OpenAI API key from the environment, or None if unset."""
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        return key if key else None

    def __repr__(self) -> str:
        status = "ready" if self.is_available() else "unavailable"
        return f"<LLMEngine model={self.model!r} status={status}>"
