"""
core/skills/memory_skill.py
============================
MemorySkill — handles memory.* intents.
Wraps core.memory_engine.MemoryEngine directly via native action handlers.
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet, Optional
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


class MemorySkill(Skill):
    """Handles memory recall and storage requests natively via MemoryEngine."""
    name               = "memory"
    description        = "Search, store, and recall from ORBIT long-term memory"
    version            = "1.0.0"
    priority           = 60
    priority_group     = SkillPriorityGroup.BUILTIN
    supported_intents  = ["memory.query", "memory.recall", "memory.remember"]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.MEMORY})

    def __init__(self, memory_service: Optional[Any] = None) -> None:
        super().__init__()
        self.memory_service = memory_service
        self._memory: Optional[Any] = None

    def _get_memory(self, context: SkillContext) -> Any:
        if self.memory_service is not None:
            return self.memory_service
        if context and getattr(context, "memory", None) is not None:
            return context.memory
        if self._memory is None:
            from core.memory_engine import MemoryEngine
            self._memory = MemoryEngine()
        return self._memory

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        t_start = time.perf_counter()
        es = getattr(context, "emergency_stop", None) if context else None
        if es is not None and (es.is_active() if hasattr(es, "is_active") else bool(es.is_set())):
            from core.cancellation import StoppedError
            raise StoppedError("EmergencyStop active — memory skill execution blocked")

        action = request.action
        args = request.action_args

        # Native execution path: structured action or args provided
        if action is not None or args is not None:
            return self._execute_native(
                action=action or "",
                args=args or {},
                request=request,
                context=context,
                t_start=t_start,
            )

        # Fail closed instead of silently falling back to runtime.run()
        return SkillResponse(
            success=False,
            message=(
                f"Action '{request.action}' is not supported by "
                f"{self.__class__.__name__}. Please rephrase your request."
            ),
            data={"status": "error", "error_code": "UNSUPPORTED_ACTION"},
            skill_name=self.name,
            latency_s=time.perf_counter() - t_start,
        )

    def _execute_native(
        self,
        action: str,
        args: Dict[str, Any],
        request: SkillRequest,
        context: SkillContext,
        t_start: float,
    ) -> SkillResponse:
        token = getattr(request, "cancellation_token", None) or getattr(context, "cancellation_token", None)
        if token is not None and getattr(token, "is_cancelled", lambda: False)():
            return SkillResponse(
                success    = False,
                message    = f"[{self.name}] Operation cancelled: {getattr(token, 'reason', '')}",
                data       = {"status": "cancelled", "reason": getattr(token, "reason", "")},
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )

        norm_action = (action or "").strip().lower()

        # Action inference from intent if not explicitly set
        if not norm_action:
            if request.intent == "memory.remember":
                norm_action = "remember"
            elif request.intent in ("memory.recall", "memory.query"):
                norm_action = "recall"

        mem = self._get_memory(context)

        try:
            if norm_action in ("remember", "store"):
                key = args.get("key")
                value = args.get("value")
                if not key or value is None:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] remember requires 'key' and 'value'.",
                        data       = {"status": "error", "error": "Missing required arguments 'key' and 'value'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                category = args.get("category")
                semantic_type = args.get("semantic_type")
                success, msg = mem.remember(
                    key=str(key),
                    value=str(value),
                    category=category,
                    semantic_type=semantic_type,
                )
                return SkillResponse(
                    success    = success,
                    message    = msg,
                    data       = {
                        "status": "success" if success else "error",
                        "key": str(key),
                        "value": str(value),
                        "message": msg,
                    },
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

            elif norm_action in ("recall", "query", "get"):
                key = args.get("key") or request.text
                if not key or not str(key).strip():
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] recall requires 'key'.",
                        data       = {"status": "error", "error": "Missing required argument 'key'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                val = mem.recall(str(key).strip())
                if val is not None:
                    return SkillResponse(
                        success    = True,
                        message    = f"Recalled {key}: {val}",
                        data       = {"status": "success", "key": str(key).strip(), "value": val},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                else:
                    return SkillResponse(
                        success    = False,
                        message    = f"No memory found for '{key}'.",
                        data       = {"status": "not_found", "key": str(key).strip()},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )

            elif norm_action in ("forget", "delete"):
                key = args.get("key")
                if not key:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] forget requires 'key'.",
                        data       = {"status": "error", "error": "Missing required argument 'key'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                success, msg = mem.forget(str(key))
                return SkillResponse(
                    success    = success,
                    message    = msg,
                    data       = {"status": "success" if success else "error", "key": str(key), "message": msg},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

            elif norm_action in ("get_preferences", "preferences"):
                prefs = mem.get_preferences()
                return SkillResponse(
                    success    = True,
                    message    = f"Retrieved {len(prefs)} preference(s).",
                    data       = {"status": "success", "preferences": prefs},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

            elif norm_action in ("resolve_alias",):
                text = args.get("text") or args.get("query") or request.text
                if not text:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] resolve_alias requires 'text'.",
                        data       = {"status": "error", "error": "Missing required argument 'text'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                resolved, alias_type = mem.resolve_alias(text)
                return SkillResponse(
                    success    = True,
                    message    = f"Resolved alias: {resolved}",
                    data       = {"status": "success", "text": text, "resolved": resolved, "type": alias_type},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

            elif norm_action in ("list_memories", "search_memory", "list"):
                mems = mem.list_memories()
                return SkillResponse(
                    success    = True,
                    message    = f"Retrieved {len(mems)} memory categories.",
                    data       = {"status": "success", "memories": mems},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

            else:
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Unknown memory action: {action!r}",
                    data       = {"status": "error", "error": f"Unknown action: {action}"},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

        except Exception as exc:
            from core.cancellation import CancelledError
            if isinstance(exc, CancelledError):
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Operation cancelled: {exc}",
                    data       = {"status": "cancelled", "reason": str(exc)},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )
            return SkillResponse(
                success    = False,
                message    = f"[{self.name}] Action '{action}' failed: {exc}",
                data       = {"status": "error", "error": str(exc)},
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )
        finally:
            if token is not None and getattr(token, "is_cancelled", lambda: False)():
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Operation cancelled: {getattr(token, 'reason', '')}",
                    data       = {"status": "cancelled", "reason": getattr(token, "reason", "")},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

    def health_check(self) -> bool:
        try:
            from core.memory_engine import MemoryEngine  # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "core.memory_engine"
        m["actions"] = [
            "remember", "recall", "search_memory",
            "get_preferences", "resolve_alias",
        ]
        return m
