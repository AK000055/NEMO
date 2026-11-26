"""
core/skills/filesystem_skill.py
================================
FileSystemSkill — handles filesystem intents.
Wraps modules.file_manager directly via native action handlers.
"""
from __future__ import annotations
import time
from typing import Any, Dict, FrozenSet, Optional
from core.skills.base import (
    Skill, SkillCapability, SkillContext, SkillPriorityGroup,
    SkillRequest, SkillResponse,
)


class FileSystemSkill(Skill):
    """Handles file and directory operations natively via modules.file_manager."""
    name               = "filesystem"
    description        = "Create folders, move/copy/delete files, list directories"
    version            = "1.0.0"
    priority           = 65
    priority_group     = SkillPriorityGroup.BUILTIN
    supported_intents  = ["filesystem", "filesystem.*"]
    capabilities: FrozenSet[SkillCapability] = frozenset({SkillCapability.FILESYSTEM})

    def __init__(self, service: Optional[Any] = None) -> None:
        super().__init__()
        self.service = service

    def _get_service(self) -> Any:
        if self.service is not None:
            return self.service
        import modules.file_manager as fm
        return fm

    def can_handle(self, request: SkillRequest) -> bool:
        return self._intent_matches(request)

    def execute(self, request: SkillRequest, context: SkillContext) -> SkillResponse:
        t_start = time.perf_counter()
        es = getattr(context, "emergency_stop", None) if context else None
        if es is not None and (es.is_active() if hasattr(es, "is_active") else bool(es.is_set())):
            from core.cancellation import StoppedError
            raise StoppedError("EmergencyStop active — filesystem skill execution blocked")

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

        svc = self._get_service()
        norm_action = (action or "").strip().lower()

        try:
            if norm_action in ("create_folder", "mkdir", "make_directory"):
                folder_path = args.get("folder_path") or args.get("path")
                if not folder_path:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] create_folder requires 'folder_path'.",
                        data       = {"status": "error", "error": "Missing required argument 'folder_path'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = svc.create_folder(folder_path)
                return self._build_response(res, t_start)

            elif norm_action in ("delete_file", "remove_file", "delete", "unlink"):
                file_path = args.get("file_path") or args.get("path")
                if not file_path:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] delete_file requires 'file_path'.",
                        data       = {"status": "error", "error": "Missing required argument 'file_path'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = svc.delete_file(file_path)
                return self._build_response(res, t_start)

            elif norm_action in ("move_file", "move", "rename"):
                src = args.get("src") or args.get("source") or args.get("src_path")
                dst = args.get("dst") or args.get("destination") or args.get("dst_path")
                if not src or not dst:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] move_file requires 'src' and 'dst'.",
                        data       = {"status": "error", "error": "Missing required arguments 'src' and 'dst'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = svc.move_file(src, dst)
                return self._build_response(res, t_start)

            elif norm_action in ("copy_file", "copy"):
                src = args.get("src") or args.get("source") or args.get("src_path")
                dst = args.get("dst") or args.get("destination") or args.get("dst_path")
                if not src or not dst:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] copy_file requires 'src' and 'dst'.",
                        data       = {"status": "error", "error": "Missing required arguments 'src' and 'dst'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                copy_fn = getattr(svc, "copy_file", None) or getattr(svc, "copy", None)
                if copy_fn is None:
                    raise AttributeError("Service has no copy or copy_file method.")
                res = copy_fn(src, dst)
                return self._build_response(res, t_start)

            elif norm_action in ("list_directory", "list_dir", "ls", "dir"):
                path = args.get("path") or args.get("folder_path") or "."
                list_fn = getattr(svc, "list_directory", None) or getattr(svc, "list_dir", None)
                if list_fn is None:
                    raise AttributeError("Service has no list_directory method.")
                res = list_fn(path)
                return self._build_response(res, t_start)

            elif norm_action in ("read_file", "read"):
                path = args.get("path") or args.get("file_path")
                if not path:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] read_file requires 'path'.",
                        data       = {"status": "error", "error": "Missing required argument 'path'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                content = svc.read_file(path)
                return SkillResponse(
                    success    = True,
                    message    = f"Read {len(content)} characters from '{path}'",
                    data       = {"status": "success", "path": path, "content": content},
                    skill_name = self.name,
                    latency_s  = time.perf_counter() - t_start,
                )

            elif norm_action in ("write_file", "write"):
                path = args.get("path") or args.get("file_path")
                content = args.get("content", "")
                if not path:
                    return SkillResponse(
                        success    = False,
                        message    = f"[{self.name}] write_file requires 'path'.",
                        data       = {"status": "error", "error": "Missing required argument 'path'"},
                        skill_name = self.name,
                        latency_s  = time.perf_counter() - t_start,
                    )
                res = svc.write_file(path, content)
                return self._build_response(res, t_start)

            else:
                return SkillResponse(
                    success    = False,
                    message    = f"[{self.name}] Unknown filesystem action: {action!r}",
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

    def _build_response(self, res: Any, t_start: float) -> SkillResponse:
        if isinstance(res, dict):
            status = res.get("status", "success")
            success = status in ("success", "partial")
            return SkillResponse(
                success    = success,
                message    = res.get("message", "Done." if success else "Failed."),
                data       = res,
                skill_name = self.name,
                latency_s  = time.perf_counter() - t_start,
            )
        return SkillResponse(
            success    = True,
            message    = str(res),
            data       = {"result": res, "status": "success"},
            skill_name = self.name,
            latency_s  = time.perf_counter() - t_start,
        )

    def health_check(self) -> bool:
        try:
            import modules.file_manager  # noqa: F401
            return True
        except ImportError:
            return False

    def metadata(self) -> Dict[str, Any]:
        m = super().metadata()
        m["module"] = "modules.file_manager"
        m["actions"] = [
            "create_folder", "delete_file", "move_file",
            "copy_file", "list_directory", "read_file", "write_file",
        ]
        return m
