"""
ORBIT — core/llm_engine.py
===========================
LLM intelligence layer — provider-agnostic abstraction.

Provider support
----------------
  GeminiProvider    — Google Gemini API (default, free)
  OllamaProvider    — local Ollama inference (optional)
  OpenAIProvider    — OpenAI stub (activates with OPENAI_API_KEY)
  ClaudeProvider    — Anthropic Claude stub (activates with ANTHROPIC_API_KEY)

Pipeline position
-----------------
  User input
    → LLMEngine.plan_workflow()    ← PRIMARY: structured JSON workflow
        success → skip AgentPlanner entirely, go straight to execution
        failure/unavailable → fall through to:
    → LLMEngine.refine_goal()      ← refine vague text
    → AgentPlanner.plan()          ← rule-based planner
    → NLPWorkflowParser            ← last-resort fallback

Design principles
-----------------
  * Fully optional — system works identically when LLM is unavailable.
  * Never crashes the host process (all exceptions caught internally).
  * Zero side-effects on AgentPlanner, ToolRegistry, or any module.
  * Config-driven provider selection via config.json.
  * Runtime switching via set_provider(name).
  * All JSON output is validated against the ToolRegistry before use.

Backward compatibility
----------------------
  The following public API is UNCHANGED:
    LLMEngine(model, verbose)
    LLMEngine.is_available() → bool
    LLMEngine.plan_workflow(command, registry, max_retries) → Optional[Workflow]
    LLMEngine.refine_goal(user_input) → Optional[str]
    LLMEngine.__repr__()

  New public API (additive, non-breaking):
    LLMEngine.ask(prompt) → str
    LLMEngine.chat(messages) → str
    LLMEngine.summarize(text) → str
    LLMEngine.get_status() → dict
    LLMEngine.set_provider(name) → bool

Config (config.json at project root)
-------------------------------------
  {
    "default_llm":   "gemini",          // provider to use
    "gemini_model":  "gemini-2.0-flash",
    "ollama_model":  "llama3.2",
    "ollama_host":   "http://localhost:11434"
  }

Environment variables
----------------------
  GEMINI_API_KEY      — required for Gemini
  OPENAI_API_KEY      — activates OpenAI provider
  ANTHROPIC_API_KEY   — activates Claude provider
  OLLAMA_HOST         — override Ollama server URL
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

# ── Type aliases ──────────────────────────────────────────────────────────────
Step     = Dict[str, Any]
Workflow = List[Step]

# ── Config defaults ───────────────────────────────────────────────────────────
_CONFIG_FILE   = Path(__file__).resolve().parent.parent / "config.json"
_DEFAULTS: Dict[str, Any] = {
    "default_llm":  "gemini",
    "gemini_model": "gemini-2.0-flash",
    "ollama_model": "llama3.2",
    "ollama_host":  "http://localhost:11434",
    # NVIDIA NIM defaults (Phase 8A) — overridden by config.json nvidia section
    "nvidia_model":   "meta/llama-3.1-70b-instruct",
    "nvidia_base_url": "https://integrate.api.nvidia.com/v1",
    "nvidia_timeout":  30,
    "nvidia_retries":  2,
}


def _load_config() -> Dict[str, Any]:
    """
    Load config.json from the project root.
    Returns defaults on any error (missing file, malformed JSON, etc.).
    Never raises.
    """
    cfg = dict(_DEFAULTS)
    try:
        if _CONFIG_FILE.exists():
            raw = _CONFIG_FILE.read_text(encoding="utf-8")
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                cfg.update(loaded)
    except Exception:
        pass   # silently fall back to defaults
    return cfg


# ── Prompt templates (preserved from original) ───────────────────────────────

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


# ── Tool schema builder (preserved from original) ────────────────────────────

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


def _strip_code_fences(text: str) -> str:
    """
    Remove markdown code fences from an LLM response.
    Some providers wrap JSON in ```json ... ``` or ``` ... ```.
    """
    text = text.strip()
    # Match ```json ... ``` or ``` ... ```
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    return text


# ── Legacy compatibility shim ─────────────────────────────────────────────────

class _LegacyClientProvider:
    """
    Wraps a raw OpenAI-style client mock into the LLMProvider interface.

    This is used by the ``LLMEngine._client`` setter so that existing code
    (including test_llm_engine.py) that does:

        llm._client = <mock_openai_client>

    continues to work without modification.  The mock client is expected to
    have a ``chat.completions.create()`` method that returns an object with
    ``choices[0].message.content``.
    """

    _PROVIDER_NAME = "_legacy"

    def __init__(self, client: Any, model_name: str = "gpt-4.1-mini") -> None:
        self._raw_client = client
        self._model      = model_name

    @property
    def provider_name(self) -> str:
        return self._PROVIDER_NAME

    @property
    def model_name(self) -> str:
        return self._model

    def is_available(self) -> bool:
        return self._raw_client is not None

    @property
    def unavailable_reason(self) -> str:
        return "" if self.is_available() else "No client injected."

    def chat(self, messages: List[Dict[str, str]]) -> str:
        """Route through the OpenAI-style mock's chat.completions.create()."""
        try:
            response = self._raw_client.chat.completions.create(
                model    = self._model,
                messages = messages,
            )
            content = response.choices[0].message.content
            return content or ""
        except Exception as exc:
            from core.providers.base import LLMProviderError
            raise LLMProviderError(f"Legacy client error: {exc}") from exc

    def ask(self, prompt: str) -> str:
        return self.chat([{"role": "user", "content": prompt}])

    def summarize(self, text: str) -> str:
        return self.ask(
            f"Summarize the following text concisely:\n\n{text[:4000]}"
        )


# ══════════════════════════════════════════════════════════════════════════════
class LLMEngine:
    """
    Provider-agnostic LLM intelligence layer for ORBIT.

    Backward-compatible public API
    --------------------------------
      plan_workflow(command, registry) → Optional[Workflow]
      refine_goal(user_input)          → Optional[str]
      is_available()                   → bool

    New API (additive)
    ------------------
      ask(prompt)            → str   — single-turn prompt
      chat(messages)         → str   — multi-turn conversation
      summarize(text)        → str   — text summarization
      get_status()           → dict  — full diagnostic info
      set_provider(name)     → bool  — runtime provider switch

    The engine is a complete no-op when no provider is available —
    the caller receives None / [] and the rule-based pipeline proceeds unchanged.
    """

    def __init__(self, model: str = "gpt-4.1-mini", verbose: bool = False) -> None:
        """
        Args:
            model:   Legacy parameter (kept for backward compat with existing callers).
                     The active model is now determined by the provider + config.json.
            verbose: Print [LLM] debug lines when True.
        """
        self._legacy_model = model    # kept for __repr__ backward compat
        self.verbose       = verbose

        # Load configuration
        self._config = _load_config()

        # Import provider registry (inside method to avoid circular imports)
        from core.providers import PROVIDER_REGISTRY
        self._registry = PROVIDER_REGISTRY

        # Initialise the configured provider
        self._provider = None
        self._init_provider(self._config.get("default_llm", "gemini"))

        # ── Phase 8B: Model Routing (MANUAL is default — existing behavior unchanged) ──
        from core.model_routing.modes import RoutingMode
        self._routing_mode: "RoutingMode" = RoutingMode.MANUAL
        self._model_router = None  # Lazy-initialized when AUTO mode is first activated

        if self.verbose:
            self._log_status()

    # ── Provider initialisation ───────────────────────────────────────────────

    def _init_provider(self, name: str) -> None:
        """
        Instantiate the named provider. Catches all exceptions — never crashes.
        """
        name = (name or "gemini").lower().strip()
        from core.providers import PROVIDER_REGISTRY

        provider_cls = PROVIDER_REGISTRY.get(name)
        if provider_cls is None:
            if self.verbose:
                print(f"[LLM] Unknown provider {name!r} — LLM unavailable.")
            self._provider = None
            return

        try:
            kwargs: Dict[str, Any] = {"verbose": self.verbose}
            # Pass model/host from config where relevant
            if name == "gemini":
                kwargs["model"] = self._config.get("gemini_model", "gemini-2.0-flash")
            elif name == "ollama":
                kwargs["model"] = self._config.get("ollama_model", "llama3.2")
                kwargs["host"]  = self._config.get("ollama_host",  "http://localhost:11434")
            elif name == "openai":
                kwargs["model"] = self._config.get("openai_model", "gpt-4o-mini")
            elif name == "claude":
                kwargs["model"] = self._config.get("claude_model", "claude-3-5-haiku-20241022")
            elif name == "nvidia":
                # Read from config.json nvidia section (Phase 8A)
                # NVIDIA_API_KEY is read from environment by NVIDIANIMProvider — never passed here
                nv_cfg = self._config.get("nvidia", {})
                kwargs["model"]       = (
                    nv_cfg.get("default_model")
                    or self._config.get("nvidia_model", "meta/llama-3.1-70b-instruct")
                )
                kwargs["base_url"]    = (
                    nv_cfg.get("base_url")
                    or self._config.get("nvidia_base_url", "https://integrate.api.nvidia.com/v1")
                )
                kwargs["timeout"]     = int(
                    nv_cfg.get("timeout_seconds")
                    or self._config.get("nvidia_timeout", 30)
                )
                kwargs["max_retries"] = int(
                    nv_cfg.get("max_retries")
                    or self._config.get("nvidia_retries", 2)
                )

            self._provider = provider_cls(**kwargs)

        except Exception as exc:
            if self.verbose:
                print(f"[LLM] Provider {name!r} failed to initialise: {exc}")
            self._provider = None

    def _log_status(self) -> None:
        """Print a one-line status summary (verbose mode)."""
        if self._provider and self._provider.is_available():
            print(
                f"[LLM] Provider ready: {self._provider.provider_name}"
                f"  model={self._provider.model_name}"
            )
        elif self._provider:
            print(
                f"[LLM] Provider {self._provider.provider_name!r} unavailable: "
                f"{self._provider.unavailable_reason}"
            )
        else:
            print("[LLM] No provider — rule-based pipeline will handle all requests.")

    # ── Public API — backward-compatible ─────────────────────────────────────

    @property
    def model(self) -> str:
        """
        Backward-compatible model property.
        Returns the active provider's model name when available,
        or the legacy default model string when no provider is ready.
        This preserves the original behaviour: ``LLMEngine().model == 'gpt-4.1-mini'``.
        """
        if self._provider and self._provider.is_available():
            return self._provider.model_name
        return self._legacy_model

    @model.setter
    def model(self, value: str) -> None:
        """
        Legacy setter — allows old test code that does ``llm.model = "x"``
        to keep working. Stores the value in _legacy_model.
        """
        self._legacy_model = value

    @property
    def _client(self) -> Optional[Any]:
        """
        Legacy ``_client`` property.

        Old code (including test_llm_engine.py) reads ``llm._client`` to check
        availability, and writes ``llm._client = <mock>`` to inject a fake
        OpenAI-style client. This shim:

        * GET  → returns the raw mock if a _LegacyClientProvider is active,
                 otherwise returns None.
        * SET  → wraps the OpenAI-style mock in _LegacyClientProvider so the
                 full provider pipeline still works.
        """
        if isinstance(self._provider, _LegacyClientProvider):
            return self._provider._raw_client
        return None

    @_client.setter
    def _client(self, client: Any) -> None:
        """
        Inject a legacy OpenAI-style mock client.
        Wraps it in _LegacyClientProvider so plan_workflow / refine_goal work.
        """
        if client is None:
            self._provider = None
        else:
            self._provider = _LegacyClientProvider(
                client     = client,
                model_name = self._legacy_model,
            )

    def is_available(self) -> bool:
        """Return True when a provider is active and ready."""
        try:
            return (
                self._provider is not None
                and self._provider.is_available()
            )
        except Exception:
            return False

    def plan_workflow(
        self,
        command: str,
        registry: Any,
        max_retries: int = 2,
    ) -> Optional[Workflow]:
        """
        Convert a natural-language command into a validated executable workflow.

        Preserved exactly from the original implementation.
        Returns None (never raises) when the LLM is unavailable.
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
                raw_json = self._provider_chat(  # type: ignore[union-attr]
                    messages=[
                        {"role": "system", "content": system_msg},
                        {"role": "user",   "content": user_msg},
                    ]
                )
                break
            except Exception as exc:
                if self.verbose:
                    print(f"[LLM] API error (attempt {attempt}): {exc}")
                if attempt == max_retries:
                    return None

        if not raw_json:
            return None

        # Strip markdown code fences if provider wrapped the response
        raw_json = _strip_code_fences(raw_json)

        # ── Parse JSON ────────────────────────────────────────────────────────
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            if self.verbose:
                print(f"[LLM] JSON parse error: {exc}\nRaw: {raw_json[:200]}")
            return None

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

    def _provider_chat(self, messages: List[Dict[str, str]]) -> str:
        """Route a chat call through the active provider. Raises on failure."""
        from core.providers.base import LLMProviderError
        try:
            return self._provider.chat(messages)  # type: ignore[union-attr]
        except LLMProviderError:
            raise
        except Exception as exc:
            raise LLMProviderError(str(exc)) from exc

    def _validate_step(
        self, step: Dict[str, Any], registry: Any, idx: int
    ) -> Optional[Step]:
        """
        Validate one raw LLM step dict against the ToolRegistry.
        Returns a cleaned step dict, or None if invalid.
        Preserved exactly from the original implementation.
        """
        if not isinstance(step, dict):
            return None

        raw_tool = step.get("tool")
        if not isinstance(raw_tool, str) or not raw_tool.strip():
            if self.verbose:
                print(f"[LLM][VALIDATE] Tool field missing or non-string: {raw_tool!r}")
            return None
        tool_name = raw_tool.strip()

        tool = registry.get_tool(tool_name)
        if tool is None:
            if self.verbose:
                print(f"[LLM][VALIDATE] Unknown tool: {tool_name!r}")
            return None

        params = step.get("params", {}) or {}
        if not isinstance(params, dict):
            params = {}

        ok, errors = registry.validate_parameters(tool_name, params)
        if not ok:
            if self.verbose:
                print(f"[LLM][VALIDATE] Param errors for {tool_name!r}: {errors}")
            hard_fail = [
                e for e in errors
                if "Missing required" in e or "got None" in e
            ]
            if hard_fail:
                return None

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

    def refine_goal(self, user_input: str) -> Optional[str]:
        """
        Convert a vague command into a precise, planner-ready goal string.
        Returns refined string, or None (caller uses original).
        Preserved exactly from the original implementation.
        """
        if not self.is_available():
            return None

        if not user_input or not user_input.strip():
            return None

        norm = user_input.strip().lower()
        if any(norm.startswith(p) for p in _DIRECT_PREFIXES):
            if self.verbose:
                print("[LLM] Input already direct — skipping refinement.")
            return None

        try:
            refined = self._provider_chat(
                messages=[
                    {"role": "system", "content": _REFINE_SYSTEM_PROMPT},
                    {"role": "user",   "content": _REFINE_USER_TEMPLATE.format(
                        input=user_input.strip()
                    )},
                ]
            )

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

    # ── New public API ────────────────────────────────────────────────────────

    def ask(self, prompt: str) -> Optional[str]:
        """
        Single-turn prompt → response.

        Returns:
            Response string on success.
            Error string prefixed with '[LLM ERROR]' on failure.
            None only when provider is unavailable (not configured).
        """
        if not self.is_available():
            return None
        try:
            return self._provider.ask(prompt)  # type: ignore[union-attr]
        except Exception as exc:
            err = str(exc)
            if self.verbose:
                print(f"[LLM] ask() failed: {err}")
            # Surface the error as a string rather than silently returning None
            return f"[LLM ERROR] {err}"

    def chat(self, messages: List[Dict[str, str]]) -> Optional[str]:
        """
        Multi-turn conversation.

        Returns:
            Response string on success.
            Error string prefixed with '[LLM ERROR]' on failure.
            None only when provider is unavailable (not configured).
        """
        if not self.is_available():
            return None
        try:
            return self._provider.chat(messages)  # type: ignore[union-attr]
        except Exception as exc:
            err = str(exc)
            if self.verbose:
                print(f"[LLM] chat() failed: {err}")
            return f"[LLM ERROR] {err}"

    def summarize(self, text: str) -> Optional[str]:
        """
        Summarize long text.

        Returns:
            Summary string, or None if the provider is unavailable.
        """
        if not self.is_available():
            return None
        try:
            return self._provider.summarize(text)  # type: ignore[union-attr]
        except Exception as exc:
            if self.verbose:
                print(f"[LLM] summarize() failed: {exc}")
            return None

    def set_provider(self, name: str) -> bool:
        """
        Switch the active LLM provider at runtime.

        Args:
            name: Provider name — 'gemini', 'ollama', 'openai', or 'claude'.

        Returns:
            True if the provider was initialised (even if not yet available),
            False if the name is unknown.
        """
        name = name.lower().strip()
        from core.providers import PROVIDER_REGISTRY
        if name not in PROVIDER_REGISTRY:
            if self.verbose:
                print(f"[LLM] Unknown provider: {name!r}")
            return False

        self._init_provider(name)
        if self.verbose:
            self._log_status()
        return True

    def get_status(self) -> Dict[str, Any]:
        """
        Return a comprehensive diagnostic dict for llm_status.

        Keys
        ----
        active_provider     : str   — provider name or 'none'
        active_model        : str   — model name or 'n/a'
        is_available        : bool
        unavailable_reason  : str   — human-readable explanation (empty if available)
        config              : dict  — loaded config.json values
        all_providers       : list  — [{name, available, reason}, ...]
        """
        from core.providers import PROVIDER_REGISTRY

        # Gather per-provider info without crashing
        all_providers = []
        for pname, pcls in PROVIDER_REGISTRY.items():
            try:
                # Re-use existing instance if it matches; otherwise a quick probe
                if self._provider and self._provider.provider_name == pname:
                    p = self._provider
                else:
                    # Lightweight instantiation for status check
                    kwargs: Dict[str, Any] = {}
                    if pname == "gemini":
                        kwargs["model"] = self._config.get("gemini_model", "gemini-2.0-flash")
                    elif pname == "ollama":
                        kwargs["model"] = self._config.get("ollama_model", "llama3.2")
                        kwargs["host"]  = self._config.get("ollama_host",  "http://localhost:11434")
                    p = pcls(**kwargs)
                all_providers.append({
                    "name":      pname,
                    "model":     p.model_name,
                    "available": p.is_available(),
                    "reason":    p.unavailable_reason if not p.is_available() else "",
                })
            except Exception as exc:
                all_providers.append({
                    "name":      pname,
                    "model":     "n/a",
                    "available": False,
                    "reason":    str(exc),
                })

        return {
            "active_provider":    self._provider.provider_name if self._provider else "none",
            "active_model":       self._provider.model_name    if self._provider else "n/a",
            "is_available":       self.is_available(),
            "unavailable_reason": (
                self._provider.unavailable_reason
                if self._provider and not self._provider.is_available()
                else ""
            ),
            "config":          self._config,
            "all_providers":   all_providers,
        }

    # ── Helpers ───────────────────────────────────────────────────────────────

    # ── Phase 8B: Capability-Oriented Routing (additive — MANUAL mode unchanged) ──────

    def set_routing_mode(self, mode: "Any") -> bool:
        """
        Switch the routing mode to MANUAL or AUTO.

        MANUAL (default): existing ask/chat/summarize behavior unchanged.
        AUTO: ask_for_capability() / chat_for_capability() use ModelRouter.

        Args:
            mode: RoutingMode.MANUAL / RoutingMode.AUTO, or the strings 'manual' / 'auto'.

        Returns:
            True if the mode was changed successfully, False for unknown mode.
        """
        from core.model_routing.modes import RoutingMode
        if isinstance(mode, str):
            try:
                mode = RoutingMode(mode.lower().strip())
            except ValueError:
                if self.verbose:
                    print(f"[LLM] Unknown routing mode: {mode!r}. Use 'manual' or 'auto'.")
                return False
        if not isinstance(mode, RoutingMode):
            return False
        self._routing_mode = mode
        if self.verbose:
            print(f"[LLM] Routing mode set to {mode.value.upper()}.")
        return True

    def get_routing_mode(self) -> str:
        """Return the current routing mode as a string ('manual' or 'auto')."""
        return self._routing_mode.value if hasattr(self, "_routing_mode") else "manual"

    def ask_for_capability(
        self,
        capability: "Any",           # ModelCapability
        prompt:     str,
        routing_options: "Any" = None,  # Optional[Dict[str, Any]]
    ) -> "Any":  # Optional[str]
        """
        Ask with capability-based model routing (AUTO mode only).

        In MANUAL mode this method behaves identically to ask().
        In AUTO mode the ModelRouter selects the best model for the capability,
        then executes the request (with bounded fallback).

        Args:
            capability:      ModelCapability enum value.
            prompt:          The prompt to send.
            routing_options: Optional dict of extra ModelRoutingRequest.build() kwargs.

        Returns:
            Response string, or "[LLM ERROR] ..." on failure, or None if unavailable.
        """
        # In MANUAL mode — fall back to existing ask() exactly
        mode = getattr(self, "_routing_mode", None)
        from core.model_routing.modes import RoutingMode
        if mode != RoutingMode.AUTO:
            return self.ask(prompt)

        # AUTO mode — use ModelRouter
        router = self._ensure_model_router()
        if router is None:
            return self.ask(prompt)  # graceful degradation

        from core.model_routing.request import ModelRoutingRequest
        from core.models.capabilities import ModelCapability

        opts = dict(routing_options) if routing_options else {}
        required = {capability} if isinstance(capability, ModelCapability) else set()

        request = ModelRoutingRequest.build(
            required_capabilities = required,
            **{k: v for k, v in opts.items() if k != "required_capabilities"},
        )

        def inference_fn(provider: str, model_id: str, p: str) -> str:
            # Request-scoped execution: temporarily use the selected provider
            return self._ask_with_provider(provider, model_id, p)

        response, _result = router.execute_routed(request, inference_fn, prompt)
        return response

    def chat_for_capability(
        self,
        capability: "Any",            # ModelCapability
        messages:   "Any",            # List[Dict[str, str]]
        routing_options: "Any" = None,
    ) -> "Any":  # Optional[str]
        """
        Chat with capability-based model routing (AUTO mode only).

        In MANUAL mode this behaves identically to chat().
        """
        mode = getattr(self, "_routing_mode", None)
        from core.model_routing.modes import RoutingMode
        if mode != RoutingMode.AUTO:
            return self.chat(messages)

        router = self._ensure_model_router()
        if router is None:
            return self.chat(messages)

        from core.model_routing.request import ModelRoutingRequest
        from core.models.capabilities import ModelCapability

        opts = dict(routing_options) if routing_options else {}
        required = {capability} if isinstance(capability, ModelCapability) else set()

        request = ModelRoutingRequest.build(
            required_capabilities = required,
            **{k: v for k, v in opts.items() if k != "required_capabilities"},
        )

        # Flatten messages to a single prompt for the inference_fn contract
        flat_prompt = "\n".join(
            f"{m.get('role', 'user')}: {m.get('content', '')}"
            for m in (messages or [])
        )

        def inference_fn(provider: str, model_id: str, p: str) -> str:
            return self._ask_with_provider(provider, model_id, p)

        response, _result = router.execute_routed(request, inference_fn, flat_prompt)
        return response

    def get_routing_stats(self) -> "Any":  # Dict[str, Any]
        """
        Return routing statistics if ModelRouter is initialized, else empty dict.
        """
        router = getattr(self, "_model_router", None)
        if router is not None:
            return router.get_routing_stats()
        return {}

    def _ensure_model_router(self) -> "Any":  # Optional[ModelRouter]
        """
        Lazily initialize and return the ModelRouter singleton.
        Returns None if initialization fails (graceful degradation).
        """
        if self._model_router is not None:
            return self._model_router
        try:
            from core.model_routing.defaults import get_model_router
            from core.models.builtin_models import register_builtin_models
            from core.models import MODEL_REGISTRY
            # Ensure built-in models are registered
            register_builtin_models(MODEL_REGISTRY)
            # Build provider_instances from ProviderManager if available, else empty
            provider_instances = {}
            try:
                from core.providers import PROVIDER_REGISTRY
                for pname, pcls in PROVIDER_REGISTRY.items():
                    # Reuse active provider instance if it matches
                    if self._provider and self._provider.provider_name == pname:
                        provider_instances[pname] = self._provider
                    else:
                        try:
                            kwargs = {}
                            if pname == "gemini":
                                kwargs["model"] = self._config.get("gemini_model", "gemini-2.0-flash")
                            elif pname == "ollama":
                                kwargs["model"] = self._config.get("ollama_model", "llama3.2")
                                kwargs["host"]  = self._config.get("ollama_host", "http://localhost:11434")
                            provider_instances[pname] = pcls(**kwargs)
                        except Exception:
                            pass
            except Exception:
                pass

            self._model_router = get_model_router(
                registry           = MODEL_REGISTRY,
                provider_instances = provider_instances,
                force_new          = False,
            )
            return self._model_router
        except Exception as exc:
            if self.verbose:
                print(f"[LLM] Could not initialize ModelRouter: {exc}")
            return None

    def _ask_with_provider(self, provider: str, model_id: str, prompt: str) -> str:
        """
        Request-scoped execution: call a specific provider/model without
        permanently switching the active engine provider.

        For NVIDIA (which supports set_model()): temporarily switches the model.
        For other providers: uses the active provider if it matches, else tries
        a fresh instance. Falls back to self.ask() on any error.
        """
        # If the selected provider matches the active one, use it directly
        if self._provider and self._provider.provider_name == provider:
            # For NVIDIA: temporarily switch model if needed
            if (hasattr(self._provider, "set_model")
                    and self._provider.model_name != model_id):
                old_model = self._provider.model_name
                try:
                    self._provider.set_model(model_id)
                    result = self._provider.ask(prompt)
                    return result
                finally:
                    self._provider.set_model(old_model)
            else:
                return self._provider.ask(prompt)

        # Different provider — instantiate a fresh instance for this request
        try:
            from core.providers import PROVIDER_REGISTRY
            pcls = PROVIDER_REGISTRY.get(provider)
            if pcls is None:
                raise ValueError(f"Unknown provider: {provider!r}")

            kwargs: "Any" = {"verbose": False}
            if provider == "gemini":
                kwargs["model"] = self._config.get("gemini_model", "gemini-2.0-flash")
            elif provider == "ollama":
                kwargs["model"] = model_id
                kwargs["host"]  = self._config.get("ollama_host", "http://localhost:11434")
            elif provider == "nvidia":
                nv_cfg = self._config.get("nvidia", {})
                kwargs["model"]       = model_id
                kwargs["base_url"]    = nv_cfg.get("base_url", "https://integrate.api.nvidia.com/v1")
                kwargs["timeout"]     = int(nv_cfg.get("timeout_seconds", 30))
                kwargs["max_retries"] = int(nv_cfg.get("max_retries", 2))
            elif provider == "openai":
                kwargs["model"] = model_id
            elif provider == "claude":
                kwargs["model"] = model_id

            instance = pcls(**kwargs)
            if not instance.is_available():
                raise RuntimeError(f"Provider {provider!r} not available")
            return instance.ask(prompt)

        except Exception as exc:
            raise RuntimeError(
                f"_ask_with_provider({provider!r}, {model_id!r}) failed: {exc}"
            ) from exc

    def __repr__(self) -> str:
        status = "ready" if self.is_available() else "unavailable"
        model  = self.model
        return f"<LLMEngine model={model!r} status={status}>"
