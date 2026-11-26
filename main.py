"""
ORBIT — main.py
================
Unified AI assistant runtime.

Pipeline
--------
  User input
    → ContextEngine.resolve_references()  (core/context_engine.py)
    → NLPWorkflowParser.parse()           (core/nlp_workflow_parser.py)
    → ContextEngine.update_from_workflow()
    → TaskAutomationEngine.run()          (modules/task_automation.py)
    → ContextEngine.update_from_result()
    → BrowserAutomation / SystemControl / FileManager

Usage
-----
  python main.py              # interactive CLI
  python main.py --debug      # verbose / debug mode
  python main.py --demo       # run built-in demo workflow

Architecture notes
------------------
  * Parser, engine, and context are all decoupled — main.py is the glue.
  * Module instances are owned by TaskAutomationEngine (lazy, shared).
  * ContextEngine resolves pronouns before parsing so chained commands
    like 'search DBMS tutorial there' work seamlessly.
  * Future LLM / voice front-ends only need to replace the input layer.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

# ── Make sure project root is importable when run directly ────────────────────
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ── Force UTF-8 output on Windows (prevents UnicodeEncodeError on cp1252 consoles) ─
# Box-drawing characters (┌ └ │ ─) used in all ORBIT banners require UTF-8.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass  # Python < 3.7 — no reconfigure method

# ── Load .env (OPENAI_API_KEY etc.) before ORBIT imports ─────────────────────
try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=_ROOT / ".env", override=False)
except ImportError:
    pass  # python-dotenv not installed — env vars must be set manually

# ── Phase 15: Production subsystem (loaded early, before ORBIT core imports) ──
try:
    from core.production.logging_config import configure_logging as _configure_logging
    from core.production.paths import ensure_directories as _ensure_dirs
    from core.production.version import NEMO_VERSION as _NEMO_VERSION, get_version_info as _get_version_info
    from core.production.first_run import is_first_run as _is_first_run, run_first_run_setup as _run_first_run_setup
    from core.production.startup_diagnostics import run_startup_diagnostics as _run_startup_diagnostics, format_startup_banner as _format_startup_banner
    from core.production.metrics import PRODUCTION_METRICS as _PROD_METRICS
    from core.production.cleanup import startup_cleanup as _startup_cleanup, register_shutdown_cleanup as _reg_shutdown_cleanup
    from core.production.resource_limits import load_resource_limits as _load_resource_limits
    _PRODUCTION_AVAILABLE = True
except Exception as _prod_import_err:
    _PRODUCTION_AVAILABLE = False

# ── ORBIT core imports ────────────────────────────────────────────────────────
from core.nlp_workflow_parser  import NLPWorkflowParser
from core.context_engine       import ContextEngine, OrbitContextEngine
from core.tool_registry        import ORBIT_REGISTRY, ToolRegistry
from core.agent_planner        import AgentPlanner, PlanResult
from core.llm_engine           import LLMEngine
from core.intent_router        import IntentRouter, IntentResult, INTENT_REGISTRY
from core.decision_router      import DecisionRouter, DecisionResult, ENGINE_REGISTRY
from core.autonomous_planner   import AutonomousPlanner, ExecutionPlan, PlanStep
from core.execution_monitor    import ExecutionMonitor, ExecutionSession, RetryPolicy, ExecutionState
from core.provider_manager     import ProviderManager, ProviderCapability, ProviderScore
from core.agent_controller     import AgentController, AgentRequest, AgentResponse, AgentState
from core.agent_loop           import AgentLoop, ExecutionContext, GoalStatus, GoalRecord
from core.cancellation         import EmergencyStop, StoppedError
from core.memory_engine        import MemoryEngine
from core.routine_engine       import RoutineEngine
from core.task_planner         import TaskPlanner, TaskPlanResult, PlanStatus, StepStatus
from core.context_awareness    import ContextAwarenessEngine
from modules.app_discovery     import DISCOVERY
from modules.task_automation   import TaskAutomationEngine
from core.voice_engine         import VoiceEngine
from core.cognitive.engine     import CognitiveStrategyEngine  # Phase 9
from core.knowledge.engine     import KnowledgeEngine           # Phase 10A
from core.document_intelligence.engine  import DocumentIntelligenceEngine  # Phase 11
from core.document_intelligence.bridge  import DocumentToEvidenceAdapter   # Phase 11
from core.reflection                    import ReflectionEngine              # Phase 12
from core.user_intelligence             import LearningEngine                # Phase 13

# ── Type alias ────────────────────────────────────────────────────────────────
Result   = Dict[str, Any]
Workflow = List[Dict[str, Any]]

# ══════════════════════════════════════════════════════════════════════════════
# ANSI colour helpers (graceful fallback on Windows without VT enabled)
# ══════════════════════════════════════════════════════════════════════════════
def _enable_ansi() -> bool:
    """Enable VT100 escape codes on Windows 10+. Returns True on success."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.SetConsoleMode(kernel.GetStdHandle(-11), 7)
        return True
    except Exception:
        return False

_ANSI = _enable_ansi()

def _c(code: str, text: str) -> str:
    """Wrap *text* in an ANSI colour code if supported."""
    return f"\033[{code}m{text}\033[0m" if _ANSI else text

def green(t: str)  -> str: return _c("92", t)
def red(t: str)    -> str: return _c("91", t)
def yellow(t: str) -> str: return _c("93", t)
def cyan(t: str)   -> str: return _c("96", t)
def bold(t: str)   -> str: return _c("1",  t)
def dim(t: str)    -> str: return _c("2",  t)


# ══════════════════════════════════════════════════════════════════════════════
# ORBITRuntime — the unified pipeline
# ══════════════════════════════════════════════════════════════════════════════
class ORBITRuntime:
    """
    Unified pipeline: NL command → parsed workflow → execution.

    Usage
    -----
        runtime = ORBITRuntime(debug=False)
        result  = runtime.run("open github and search AI news")
        print(result["status"])

    The runtime is stateful — the TaskAutomationEngine keeps the browser
    session alive between calls so chained commands share one browser window.
    """

    VERSION = "1.7.0"

    def __init__(self, debug: bool = False) -> None:
        self.debug    = debug

        # ── DEV-1.4: Config loading (must precede ALL subsystem constructors) ──
        _raw_cfg: dict = {}
        _cfg_path = _ROOT / "config.json"
        if _cfg_path.exists():
            import json as _json
            with open(_cfg_path, encoding="utf-8") as _f:
                _raw_cfg = _json.load(_f)
            if not isinstance(_raw_cfg, dict):
                raise ValueError(
                    f"config.json root must be a JSON object (dict), "
                    f"got {type(_raw_cfg).__name__}"
                )

        self.emergency_stop = EmergencyStop()
        self.parser   = NLPWorkflowParser(verbose=debug)
        self.engine   = TaskAutomationEngine(
            verbose=debug,
            emergency_stop=self.emergency_stop,
        )
        self.context  = ContextEngine(debug=debug)
        self.registry = ORBIT_REGISTRY
        if hasattr(self.registry, "bind_emergency_stop"):
            self.registry.bind_emergency_stop(self.emergency_stop)
        self.memory   = MemoryEngine(verbose=debug)
        self.planner  = AgentPlanner(
            registry=ORBIT_REGISTRY,
            verbose=debug,
            memory=self.memory,
        )
        self.llm       = LLMEngine(verbose=debug)
        self.discovery = DISCOVERY   # ApplicationDiscovery singleton
        self.routine   = RoutineEngine(verbose=debug)
        self.task_planner = TaskPlanner(
            registry     = ORBIT_REGISTRY,
            engine       = self.engine,
            memory       = self.memory,
            routine      = self.routine,
            agent_planner= self.planner,
            nlp_parser   = self.parser,
            verbose      = debug,
        )
        self._history: List[Dict[str, Any]] = []
        self._last_plan: Optional[PlanResult] = None   # exposed for 'plan' debug cmd

        # ── Intent Router (ORBIT Brain — stage 1) ────────────────────────────
        # Classifies every command before it reaches the planner.
        # Does NOT execute actions — classification only.
        self.router: IntentRouter = IntentRouter(llm=self.llm, verbose=False)
        # Rolling history of the last HISTORY_SIZE IntentResults
        from core.intent_router import HISTORY_SIZE
        self.intent_history: Deque[IntentResult] = deque(maxlen=HISTORY_SIZE)

        # ── Decision Router (ORBIT Brain — stage 2) ──────────────────────────
        # Maps IntentResult → engine / provider / planner decision.
        # Purely observational in Phase 2 — attaches metadata only.
        self.decision_router: DecisionRouter = DecisionRouter(
            llm=self.llm, verbose=False
        )
        self.decision_history: Deque[DecisionResult] = deque(maxlen=HISTORY_SIZE)

        # ── Autonomous Planner (ORBIT Brain — stage 3) ────────────────────────
        # Converts IntentResult + DecisionResult + Context + Memory
        # into a structured ExecutionPlan.
        # Observational in Phase 3 — plan attached as metadata only.
        self.autonomous_planner: AutonomousPlanner = AutonomousPlanner(
            llm=self.llm, verbose=False
        )
        self.plan_history: Deque[ExecutionPlan] = deque(maxlen=HISTORY_SIZE)

        # ── Execution Monitor (ORBIT Brain — stage 4) ────────────────────────
        # Supervises plan execution: observes engine calls, records step-level
        # state, enforces retry policy, maintains execution history.
        # Purely observational in Phase 4 — wraps engine.run() with before/after
        # hooks; no execution logic moves into the monitor.
        self.execution_monitor: ExecutionMonitor = ExecutionMonitor(
            retry_policy=RetryPolicy(max_retries=3),
            verbose=False,
        )

        # ── Provider Manager (ORBIT Brain — stage 5) ──────────────────────
        # Intelligent AI provider selection: discovers all registered providers,
        # scores them per task, selects the best available, and handles fallback.
        # The Decision Router and Planner query this for provider recommendations.
        # Never executes prompts — only selects providers.
        self.provider_manager: ProviderManager = ProviderManager(
            llm_engine = self.llm,
            verbose    = False,
        )

        # ── Phase 9: Cognitive Strategy Engine ──────────────────────────────────
        # Determines HOW ORBIT approaches every task before planning or
        # model selection begins. Wired into AgentController as Stage 3.5.
        _cog_cfg = _raw_cfg.get("cognitive", {})
        self.cognitive_engine: CognitiveStrategyEngine = CognitiveStrategyEngine(
            config=_cog_cfg
        )

        # ── Phase 10A: Knowledge Engine ───────────────────────────────────────────────
        # Acquires, normalises, evaluates, and synthesises knowledge from
        # Memory and Context before the Decision Router runs.
        # Activated by AgentController at Stage 3.7 for research/planning/hybrid.
        _ke_cfg = _raw_cfg.get("knowledge_core", {})
        self.knowledge_engine: KnowledgeEngine = KnowledgeEngine(config=_ke_cfg)

        # ── Phase 12: Reflection Engine ──────────────────────────────────────────
        # Quality-control layer executed after response generation.
        # Evaluates, never generates.  Reports, never modifies.
        _ref_cfg = _raw_cfg.get("reflection", {})
        self.reflection_engine: ReflectionEngine = ReflectionEngine(config=_ref_cfg)

        # ── Context Awareness Engine (high-level situational awareness) ───────
        self.awareness = ContextAwarenessEngine(
            context        = self.context,
            memory         = self.memory,
            routine        = self.routine,
            vision         = None,           # VisionSystem attached after TaskAutomationEngine init
            runtime_history= self._history,
            verbose        = debug,
        )

        # ── ORBIT Context Engine (unified situational awareness + planner state) ─
        # Provides: detect_current_activity(), detect_active_project(),
        #           summarize_context(), get_recent_actions(), suggest_next_actions()
        # and routes "what am i doing" / "continue my work" queries.
        self.context_engine = OrbitContextEngine(
            context         = self.context,
            memory          = self.memory,
            routine         = self.routine,
            vision          = None,          # VisionSystem attached after init
            runtime_history = self._history,
            verbose         = debug,
        )

        # ── Agent Controller (ORBIT Brain — stage 6) ────────────────────
        # Central orchestration layer: coordinates all intelligent subsystems.
        # Receives every request, consults Memory/Context, classifies intent,
        # routes decisions, selects provider, invokes planner, supervises
        # execution, and returns a structured AgentResponse.
        # Does NOT replace any existing component — only orchestrates them.
        self.agent_controller: AgentController = AgentController(
            intent_router      = self.router,
            decision_router    = self.decision_router,
            provider_manager   = self.provider_manager,
            autonomous_planner = self.autonomous_planner,
            execution_monitor  = self.execution_monitor,
            memory             = self.memory,
            context_engine     = self.context_engine,
            llm                = self.llm,
            verbose            = False,
            cognitive_engine   = self.cognitive_engine,  # Phase 9
            emergency_stop     = self.emergency_stop,    # M1.5 shared latch
        )

        # ── DEV-1.4: Development subsystem wiring ──────────────
        _dev_cfg = _raw_cfg.get("development", {})
        if isinstance(_dev_cfg, dict) and _dev_cfg.get("enabled", False):
            from core.development.audit_record import get_shared_audit_log
            from core.development.work_scope_registry import WorkScopeRegistry
            from core.development.task_store import DevelopmentTaskStore
            _audit_path = _ROOT / "data" / "dev_audit.jsonl"
            self._dev_audit = get_shared_audit_log(_audit_path, enable_hash_chain=True)
            _dev_registry = WorkScopeRegistry(
                audit_log=self._dev_audit,
                require_audit=True,
            )
            self._dev_store = DevelopmentTaskStore(registry=_dev_registry)
            self.agent_controller.attach_dev_store(self._dev_store)

        # ── Wire context engine into execution engine ─────────────────────────
        # Allows workflow steps with module='context' to resolve to the live
        # OrbitContextEngine instance instead of raising an unknown-module error.
        self.engine.attach_context_engine(self.context_engine)

        # -- Agent Loop (Agent Mode v1) ----------------------------------------
        # Goal-oriented autonomous execution. Iterates over ExecutionPlan steps
        # one at a time via runtime.run(). Attached to AgentController Stage 10.
        self.agent_loop: AgentLoop = AgentLoop(
            planner        = self.autonomous_planner,
            memory         = self.memory,
            verbose        = False,
            emergency_stop = self.emergency_stop,
        )
        self.agent_controller.attach_loop(self.agent_loop)

        # ── Skill System (Phase 7) ────────────────────────────────────────────
        # SkillManager owns the SkillRegistry and lifecycle of all built-in skills.
        # Attached to AgentController as Stage 7.5 — consulted before the Planner.
        from core.skills.manager import SkillManager
        self.skill_manager: SkillManager = SkillManager(
            runtime = self,
            verbose = False,
        )
        self.skill_manager.load_builtin_skills()
        self.agent_controller.attach_skill_manager(self.skill_manager)

        # ── Wire Knowledge Engine ───────────────────────────────────────────────────
        self.agent_controller.attach_knowledge_engine(self.knowledge_engine)

        # ── Wire Reflection Engine (Phase 12) ──────────────────────────────────────
        self.agent_controller.attach_reflection_engine(self.reflection_engine)

        # ── Phase 22 / Phase 23B: External API Services & Stage 7.6 Wiring ────────
        self.api_catalog_registry: Optional[Any] = None
        self.contract_registry: Optional[Any] = None
        self.credential_manager: Optional[Any] = None
        self.confirmation_store: Optional[Any] = None
        self.network_security_policy: Optional[Any] = None
        self.operation_side_effect_classifier: Optional[Any] = None
        self.api_policy_engine: Optional[Any] = None
        self.security_auditor: Optional[Any] = None
        self.api_execution_engine: Optional[Any] = None
        self.capability_resolver: Optional[Any] = None
        self.api_capability_service: Optional[Any] = None
        self.external_api_adapter: Optional[Any] = None
        self.capability_planner: Optional[Any] = None
        self.orchestration_engine: Optional[Any] = None
        self.plan_store: Optional[Any] = None
        self.durable_confirmation_store: Optional[Any] = None
        self.step_confirmation_presenter: Optional[Any] = None

        try:
            from core.external_api.registry import ApiCatalogRegistry
            from core.external_api.contract_registry import ContractRegistry
            from core.external_api.credential_manager import CredentialManager
            from core.external_api.confirmation_binding import ConfirmationStore
            from core.external_api.network_policy import NetworkSecurityPolicy
            from core.external_api.risk_classifier import OperationSideEffectClassifier
            from core.external_api.policy_engine import ApiPolicyEngine
            from core.external_api.security_auditor import SecurityAuditor
            from core.external_api.execution_engine import ApiExecutionEngine
            from core.external_api.capability_resolver import CapabilityResolver
            from core.external_api.api_capability_service import ApiCapabilityService
            from core.external_api.knowledge_adapter import ExternalApiAdapter

            self.api_catalog_registry = ApiCatalogRegistry()
            self.contract_registry = ContractRegistry()
            self.credential_manager = CredentialManager()
            self.confirmation_store = ConfirmationStore()
            self.network_security_policy = NetworkSecurityPolicy()
            self.operation_side_effect_classifier = OperationSideEffectClassifier()
            self.api_policy_engine = ApiPolicyEngine(
                classifier=self.operation_side_effect_classifier,
                contract_registry=self.contract_registry,
            )
            self.security_auditor = SecurityAuditor()
            self.api_execution_engine = ApiExecutionEngine(
                catalog_registry=self.api_catalog_registry,
                contract_registry=self.contract_registry,
                credential_manager=self.credential_manager,
                network_policy=self.network_security_policy,
                policy_engine=self.api_policy_engine,
                confirmation_store=self.confirmation_store,
                security_auditor=self.security_auditor,
            )
            self.capability_resolver = CapabilityResolver()
            self.api_capability_service = ApiCapabilityService(
                execution_engine=self.api_execution_engine,
                catalog_registry=self.api_catalog_registry,
                contract_registry=self.contract_registry,
                policy_engine=self.api_policy_engine,
                confirmation_store=self.confirmation_store,
                credential_manager=self.credential_manager,
                capability_resolver=self.capability_resolver,
            )

            # Wire into AgentController primary execution path (Stage 7.6)
            self.agent_controller.attach_api_capability_service(self.api_capability_service)

            # Register ExternalApiAdapter with KnowledgeEngine (GAP-23-005)
            if hasattr(self, "knowledge_engine") and self.knowledge_engine is not None:
                if hasattr(self.knowledge_engine, "registry"):
                    if "api" not in self.knowledge_engine.registry:
                        self.external_api_adapter = ExternalApiAdapter(
                            catalog_registry=self.api_catalog_registry,
                            contract_registry=self.contract_registry,
                            capability_resolver=self.capability_resolver,
                            policy_engine=self.api_policy_engine,
                        )
                        self.knowledge_engine.registry.register(self.external_api_adapter)
        except Exception as _api_exc:
            import logging as _apilog
            _apilog.getLogger("orbit.external_api").warning(
                "[EXTERNAL_API] Phase 22/23B init failed (non-fatal): %s", _api_exc
            )

        # ── Phase 25C-1: Multi-Step Planning & Orchestration Engine Wiring ────────
        try:
            from core.external_api.capability_planner import CapabilityPlanner
            from core.external_api.orchestration_engine import OrchestrationEngine

            _oauth_mgr = getattr(self, "oauth_manager", None)
            _health_trk = getattr(self, "health_tracker", None)

            if (
                self.api_capability_service is not None
                and self.api_policy_engine is not None
                and self.credential_manager is not None
            ):
                self.capability_planner = CapabilityPlanner(
                    capability_service=self.api_capability_service,
                    policy_engine=self.api_policy_engine,
                    credential_manager=self.credential_manager,
                    oauth_manager=_oauth_mgr,
                )

            if (
                self.api_execution_engine is not None
                and self.api_policy_engine is not None
                and self.confirmation_store is not None
                and self.credential_manager is not None
                and self.security_auditor is not None
            ):
                self.orchestration_engine = OrchestrationEngine(
                    execution_engine=self.api_execution_engine,
                    policy_engine=self.api_policy_engine,
                    confirmation_store=self.confirmation_store,
                    credential_manager=self.credential_manager,
                    security_auditor=self.security_auditor,
                    health_tracker=_health_trk,
                    oauth_manager=_oauth_mgr,
                    contract_registry=self.contract_registry,
                )

            if hasattr(self, "agent_controller") and self.agent_controller is not None:
                if self.capability_planner is not None and hasattr(self.agent_controller, "attach_capability_planner"):
                    self.agent_controller.attach_capability_planner(self.capability_planner)
                if self.orchestration_engine is not None and hasattr(self.agent_controller, "attach_orchestration_engine"):
                    self.agent_controller.attach_orchestration_engine(self.orchestration_engine)

            from core.plan_execution_store import PlanExecutionStore
            self.plan_store = PlanExecutionStore()
            if hasattr(self, "agent_controller") and self.agent_controller is not None:
                if hasattr(self.agent_controller, "attach_plan_store"):
                    self.agent_controller.attach_plan_store(self.plan_store)

            from core.durable_confirmation_store import DurableConfirmationStore
            self.durable_confirmation_store = DurableConfirmationStore()
            if hasattr(self, "agent_controller") and self.agent_controller is not None:
                if hasattr(self.agent_controller, "attach_durable_confirmation_store"):
                    self.agent_controller.attach_durable_confirmation_store(self.durable_confirmation_store)

            from core.step_confirmation_presenter import StepConfirmationPresenter
            _auditor = getattr(self, "security_auditor", None)
            self.step_confirmation_presenter = StepConfirmationPresenter(security_auditor=_auditor)
            if hasattr(self, "agent_controller") and self.agent_controller is not None:
                if hasattr(self.agent_controller, "attach_step_confirmation_presenter"):
                    self.agent_controller.attach_step_confirmation_presenter(self.step_confirmation_presenter)
        except Exception as _plan_exc:
            import logging as _planlog
            _planlog.getLogger("orbit.external_api").warning(
                "[EXTERNAL_API] Phase 25C CapabilityPlanner/OrchestrationEngine init failed (non-fatal): %s", _plan_exc
            )
            self.capability_planner = None
            self.orchestration_engine = None
            self.plan_store = None
            self.durable_confirmation_store = None
            self.step_confirmation_presenter = None

        # ── Phase 13: User Intelligence & Personalization ────────────────────────
        # Local, deterministic, privacy-first learning engine.
        # Observes user behaviour (habits, preferences, workflows) without LLMs.
        # Never delays or breaks any command. Errors are silently discarded.
        _ui_cfg = _raw_cfg.get("user_intelligence", {})

        self.learning_engine: LearningEngine = LearningEngine(config=_ui_cfg)

        # ── Phase 14: Multimodal Intelligence ────────────────────────────────────
        # Provider-independent multimodal processing layer.
        # Routing deferred to ModelRouter (sole model-selection authority).
        # NVIDIA specialized models are registered as disabled by default
        # (self-hosted NIM containers) or enabled (hosted API).
        # Failure to init any part of multimodal NEVER fails NEMO startup.
        self.multimodal: Optional["Any"] = None  # MultimodalCoordinator or None
        try:
            from core.multimodal import (
                MultimodalRouter,
                MultimodalMetrics,
                DocumentEnrichmentBridge,
                register_nvidia_specialized_models,
                create_pipelines,
            )
            from core.models.registry  import ModelRegistry as _MR
            from core.model_routing.router      import ModelRouter as _ModelRouter
            from core.model_routing.policy      import SelectionPolicy as _SP
            from core.model_routing.reliability import ModelPerformanceStore as _MPS

            # Build a dedicated ModelRegistry for multimodal models.
            # Separate from provider_manager's internal registry so Phase 14
            # models don't mix with Phase 5 provider scoring.
            self._mm_registry = _MR()
            register_nvidia_specialized_models(self._mm_registry)

            # Build a MultimodalRouter backed by a fresh ModelRouter.
            # This router shares the same policy/perf logic as the main router.
            _mm_model_router = _ModelRouter(
                registry           = self._mm_registry,
                policy             = _SP(),
                perf_store         = _MPS(),
                provider_instances = self.provider_manager.get_provider_instances()
                                     if hasattr(self.provider_manager, "get_provider_instances")
                                     else {},
                verbose            = debug,
            )
            self.mm_router: MultimodalRouter = MultimodalRouter(
                model_router      = _mm_model_router,
                user_intelligence = self.learning_engine,
                verbose           = debug,
            )

            # Multimodal pipeline registry
            self.mm_pipelines = create_pipelines(
                mm_router        = self.mm_router,
                provider_manager = self.provider_manager,
            )

            # Thread-safe multimodal metrics
            self.mm_metrics: MultimodalMetrics = MultimodalMetrics()

            # Document enrichment bridge (additive over DocumentIntelligenceEngine)
            self.doc_enrichment: DocumentEnrichmentBridge = DocumentEnrichmentBridge(
                mm_router        = self.mm_router,
                provider_manager = self.provider_manager,
            )

            if debug:
                import logging as _mmlog
                _mmlog.getLogger("orbit.multimodal").info(
                    "[MULTIMODAL] Phase 14 initialized: %d pipelines, "
                    "%d models in mm_registry",
                    len(self.mm_pipelines),
                    len(self._mm_registry.list_models()),
                )

        except Exception as _mm_exc:
            import logging as _mmlog
            _mmlog.getLogger("orbit.multimodal").warning(
                "[MULTIMODAL] Phase 14 init failed (non-fatal): %s", _mm_exc
            )
            # Graceful degradation — NEMO continues without multimodal
            self.mm_router     = None  # type: ignore[assignment]
            self.mm_pipelines  = {}
            self.mm_metrics    = None  # type: ignore[assignment]
            self.doc_enrichment = None  # type: ignore[assignment]


        # ── Startup tool validation ───────────────────────────────────────────
        # Always run silently; in debug mode print each [TOOL VALIDATION] line.
        vr = self.registry.validate_registry(silent=not debug)
        if not vr["ok"]:
            import logging as _logging
            _logging.getLogger("orbit.tool_validation").warning(
                "[TOOL VALIDATION] %d broken tool(s): %s",
                len(vr["errors"]), ", ".join(vr["errors"]),
            )
            if not debug:
                # Print a compact warning even in normal mode so the user sees it
                print(yellow(
                    f"  ⚠  [TOOL VALIDATION] {len(vr['errors'])} broken tool(s): "
                    + ", ".join(vr["errors"])
                ))

        if debug:
            if self.llm.is_available():
                status = f"ready  provider={self.llm._provider.provider_name}  model={self.llm.model}"
            else:
                reason = ""
                if self.llm._provider:
                    reason = f" — {self.llm._provider.unavailable_reason}"
                status = f"unavailable{reason}"
            print(dim(f"  [LLM] {status}"))
            print(dim(f"  [MEMORY] {self.memory}"))
            print(dim(f"  [ROUTINE] {self.routine}"))

        # ── Phase 15: Attach production subsystem ─────────────────────────────
        self._config = _raw_cfg  # expose config dict for diagnostics
        if _PRODUCTION_AVAILABLE:
            try:
                self.production_metrics = _PROD_METRICS
                self.resource_limits    = _load_resource_limits(_raw_cfg)
                self._system_health     = None   # populated by run_startup_diagnostics
            except Exception:
                pass

        # ── Phase 21A: Presence Engine ────────────────────────────────────────
        # Foundational Presence subsystem: local desktop observation.
        # Failure to init Presence is NEVER fatal — NEMO continues without it.
        # Default mode: OFF (observation requires explicit user activation).
        self.presence: Optional["Any"] = None
        try:
            from core.presence import PRESENCE_ENGINE as _PE, PresenceMode as _PM
            _presence_cfg = _raw_cfg.get("presence", {})
            _PE._apply_config(_presence_cfg)
            self.presence = _PE
            # Default mode is OFF — user must explicitly switch to SIMPLE/LIVE/HYPER
            _default_mode_str = _presence_cfg.get("default_mode", "OFF")
            try:
                _default_mode = _PM(_default_mode_str)
            except ValueError:
                _default_mode = _PM.OFF
            if _default_mode != _PM.OFF:
                self.presence.set_mode(_default_mode)
            if debug:
                import logging as _plog
                _plog.getLogger("orbit.presence").info(
                    "[PRESENCE] Phase 21A initialized. Default mode: %s", _default_mode
                )
        except Exception as _pe:
            import logging as _plog
            _plog.getLogger("orbit.presence").warning(
                "[PRESENCE] Phase 21A init failed (non-fatal): %s", _pe
            )
            self.presence = None

        # ── Phase 21E-C: ConversationManager ─────────────────────────────────
        # Thin orchestration layer: routes each turn through intent, cognitive
        # strategy, model routing, and agent execution subsystems.
        # Failure is NEVER fatal — NEMO continues without it.
        # NO session is created here; NO model is called; NO TTS; NO execution.
        self.conversation_manager: Optional["Any"] = None
        self.voice_adapter:        Optional["Any"] = None
        try:
            from core.conversation.session import ConversationSessionManager
            from core.conversation.context import ConversationContextBuilder
            from core.conversation.manager import ConversationManager
            from core.conversation.voice_adapter import VoiceAdapter

            _cm = ConversationManager(
                session_manager  = ConversationSessionManager(),
                context_builder  = ConversationContextBuilder(
                    learning_engine=getattr(self, "learning_engine", None)
                ),
                intent_router    = self.router,
                agent_controller = self.agent_controller,
                llm              = self.llm,
                cognitive_engine = self.cognitive_engine,
                presence_engine  = self.presence,
                context_engine   = self.context_engine,
                verbose          = debug,
                runtime          = self,
            )
            _cm.start()
            _cm.subscribe_to_presence()
            self.conversation_manager = _cm

            self.voice_adapter = VoiceAdapter(
                conversation_manager = _cm,
                voice_engine         = None,  # attached when VoiceEngine is started
            )
            if debug:
                import logging as _cmlog
                _cmlog.getLogger("orbit.conversation").info(
                    "[CM] Phase 21E-C ConversationManager initialized."
                )
        except Exception as _cm_exc:
            import logging as _cmlog
            _cmlog.getLogger("orbit.conversation").warning(
                "[CM] Phase 21E-C init failed (non-fatal): %s", _cm_exc
            )
            self.conversation_manager = None
            self.voice_adapter        = None

    # ── Public API ────────────────────────────────────────────────────────────

    def run(self, command: str) -> Result:
        """
        Full pipeline: parse *command* then execute the resulting workflow.

        Args:
            command: Raw natural-language user input.

        Returns:
            Execution result dict from TaskAutomationEngine.run(), augmented
            with 'workflow' (the parsed steps) and 'command' keys.
        """
        if not command or not command.strip():
            return {
                "status":  "error",
                "message": "Empty command — nothing to do.",
                "command": command,
                "workflow": [],
            }

        # ── Step 0: Try long-term memory NLP extraction ──────────────────────
        memory_result = self.memory.extract_and_store(command)
        if memory_result is not None:
            success, msg = memory_result
            return {
                "status":  "success" if success else "error",
                "message": msg,
                "command": command,
                "workflow": [],
                "parse_ms": 0,
                "steps_passed": 0, "steps_failed": 0, "steps_skipped": 0,
            }

        # ── Step 1: Resolve contextual references ─────────────────────────
        resolved = self.context.resolve_references(command)
        if resolved != command and self.debug:
            print(dim(f"  [CONTEXT] '{command}' → '{resolved}'"))

        # ── Step 1a: Intent classification (ORBIT Brain — stage 1) ────────
        # Classifies the resolved command BEFORE any planner sees it.
        # Purely observational in v1 — does not change execution routing.
        _intent_result = self.router.classify(resolved)
        self.intent_history.append(_intent_result)
        if self.debug:
            print(dim(
                f"  [INTENT] {_intent_result.intent}  "
                f"conf={_intent_result.confidence:.2f}  "
                f"method={_intent_result.method}  "
                f"source={_intent_result.source}  "
                f"entities={_intent_result.entities!r}  "
                f"time={_intent_result.classification_time_ms:.1f}ms"
            ))

        # ── Step 1b: Decision routing (ORBIT Brain — stage 2) ─────────────
        # Maps intent → engine / provider / planner_required.
        # Observational in Phase 2 — decision metadata attached to result;
        # does not yet change which execution branch is taken.
        _decision = self.decision_router.decide(_intent_result)
        self.decision_history.append(_decision)
        if self.debug:
            print(dim(
                f"  [DECISION] engine={_decision.engine}  "
                f"provider={_decision.provider}  "
                f"planner={_decision.planner_required}  "
                f"conf={_decision.confidence:.2f}  "
                f"time={_decision.decision_time_ms:.1f}ms"
            ))

        # ── Step 1c: Autonomous planning (ORBIT Brain — stage 3) ────────────
        # Converts intent + decision + context + memory into ExecutionPlan.
        # Observational in Phase 3 — plan attached as metadata only;
        # the existing LLM → AgentPlanner → NLPParser pipeline is unchanged.
        _plan = self.autonomous_planner.plan(
            goal            = resolved,
            intent_result   = _intent_result,
            decision_result = _decision,
            context         = self.context_engine,
            memory          = self.memory,
            runtime_state   = {"history": list(self._history[-5:])},
        )
        self.plan_history.append(_plan)
        if self.debug:
            print(dim(
                f"  [PLAN] mode={_plan.metadata.get('mode', '?')}  "
                f"steps={_plan.estimated_steps}  "
                f"duration={_plan.estimated_duration:.1f}s  "
                f"conf={_plan.confidence:.2f}  "
                f"confirm={_plan.requires_confirmation}  "
                f"time={_plan.metadata.get('planning_time_ms', 0):.1f}ms"
            ))

        return self.execute_direct(
            command,
            resolved=resolved,
            intent_result=_intent_result,
            decision=_decision,
            plan=_plan,
        )

    def execute_direct(
        self,
        command: str,
        *,
        resolved: Optional[str] = None,
        intent_result: Optional[Any] = None,
        decision: Optional[Any] = None,
        plan: Optional[Any] = None,
        confirmation_context: Optional[Dict[str, Any]] = None,
    ) -> Result:
        """
        Phase 26I: Targeted workflow planning and engine execution without
        re-running memory extraction, context resolution, intent routing,
        decision routing, or autonomous planning.

        Called by AgentController Stage 10 and by ORBITRuntime.run().
        """
        self.emergency_stop.check()

        if not command or not command.strip():
            return {
                "status":   "error",
                "message":  "Empty command — nothing to do.",
                "command":  command,
                "workflow": [],
            }

        from types import SimpleNamespace as _SNS
        resolved = resolved if resolved is not None else command
        _intent_result = intent_result if intent_result is not None else _SNS(
            intent="unknown",
            confidence=0.0,
            method="direct",
            source="agent_controller",
            entities={},
            classification_time_ms=0.0,
        )
        _decision = decision if decision is not None else _SNS(
            engine="direct",
            provider=None,
            planner_required=False,
            confidence=0.0,
            decision_time_ms=0.0,
        )
        _plan = plan if plan is not None else _SNS(
            metadata={"mode": "direct"},
            estimated_steps=0,
            confidence=0.0,
            requires_confirmation=False,
            estimated_duration=0.0,
            summary="",
        )

        t0 = time.perf_counter()
        used_planner = False
        llm_planned  = False

        # ── Step 1b: LLM workflow planning (PRIMARY — full structured plan) ──
        llm_workflow = self.llm.plan_workflow(resolved, self.registry)
        if llm_workflow is not None:
            workflow    = llm_workflow
            goal        = resolved
            llm_planned = True
            if self.debug:
                tools = [s.get("action") for s in workflow]
                print(dim(f"  [LLM] Workflow: {len(workflow)} step(s) → {tools}"))
        else:
            # ── Step 1c: LLM goal refinement (secondary — text → text) ────────
            refined = self.llm.refine_goal(resolved)
            goal    = refined if refined else resolved
            if refined and self.debug:
                print(dim(f"  [LLM] Refined: '{refined}'"))

            # ── Step 2: AgentPlanner (rule-based, registry-aware) ─────────────
            plan_result = self.planner.plan(goal, self.context.snapshot())
            self._last_plan = plan_result

            if plan_result is not None and plan_result.confidence != "LOW":
                workflow     = plan_result.workflow
                used_planner = True
                if self.debug:
                    print(dim(
                        f"  [PLANNER] confidence={plan_result.confidence} "
                        f"score={plan_result.score:.2f} "
                        f"tools={plan_result.tools_used}"
                    ))
                # ── Register plan state with OrbitContextEngine ───────────
                self.context_engine.register_planner_state(
                    plan_result, source="AgentPlanner"
                )
            else:
                # ── Step 3: NLP parser (last-resort fallback) ─────────────────
                workflow = self.parser.parse(goal)
                if self.debug and plan_result is not None:
                    print(dim("  [PLANNER] LOW confidence — falling back to NLP parser"))
                # Register low-confidence state so suggestions can surface it
                if plan_result is not None:
                    self.context_engine.register_planner_state(
                        plan_result, source="NLPParser"
                    )

        parse_ms = round((time.perf_counter() - t0) * 1000, 1)


        if self.debug:
            if llm_planned:
                src = "LLM"
            elif used_planner:
                src = "AgentPlanner"
            else:
                src = "NLPParser"
            self._log_parse(goal if not llm_planned else resolved, workflow, parse_ms, source=src)


        # ── Step 3: Update context from parsed workflow ───────────────────
        self.context.update_from_workflow(workflow)

        # ── Step 4: Filter unknown steps ──────────────────────────────────
        executable = [s for s in workflow if s.get("module") != "unknown"]
        unknown    = [s for s in workflow if s.get("module") == "unknown"]

        if unknown:
            for s in unknown:
                raw = s["params"].get("raw_command", "")
                _print_warning(f"Skipping unrecognised fragment: {raw!r}")

        if not executable:
            return {
                "status":   "error",
                "message":  "No executable steps could be parsed from your command.",
                "command":  command,
                "workflow": workflow,
                "parse_ms": parse_ms,
            }

        # ── Step 5: Execute (supervised by Execution Monitor) ──────────────
        # Phase 4: Monitor observes the engine call.
        # start_session() creates an ExecutionSession from the plan.
        # record_result() maps engine results → step states + progress.
        _em_session = self.execution_monitor.start_session(
            plan     = _plan,
            goal     = resolved,
            metadata = {
                "intent":   _intent_result.intent,
                "engine":   _decision.engine,
                "provider": _decision.provider,
            },
        )
        if self.debug:
            print(dim(
                f"  [MONITOR] Session started  id={_em_session.session_id[:8]}  "
                f"steps={_em_session.total_steps}"
            ))

        import inspect as _inspect
        _run_sig = _inspect.signature(self.engine.run)
        if "confirmation_context" in _run_sig.parameters:
            result = self.engine.run(
                executable,
                workflow_name=command[:60] + ("…" if len(command) > 60 else ""),
                confirmation_context=confirmation_context,
            )
        else:
            result = self.engine.run(
                executable,
                workflow_name=command[:60] + ("…" if len(command) > 60 else ""),
            )

        # Record result in monitor (observational — no execution logic)
        self.execution_monitor.record_result(_em_session, result, executable)
        if self.debug:
            print(dim(
                f"  [MONITOR] Session closed   id={_em_session.session_id[:8]}  "
                f"status={_em_session.status.value}  "
                f"progress={_em_session.progress:.0%}  "
                f"retries={_em_session.retry_count}"
            ))

        # Augment result
        result["command"]                 = command
        result["resolved_command"]        = resolved
        result["workflow"]                = workflow
        result["parse_ms"]                = parse_ms
        result["intent"]                  = _intent_result.intent
        result["intent_confidence"]       = _intent_result.confidence
        result["intent_source"]           = _intent_result.source
        result["intent_entities"]         = _intent_result.entities
        result["classification_time_ms"]  = _intent_result.classification_time_ms
        # Decision Router metadata (Phase 2 — observational)
        result["decision_engine"]         = _decision.engine
        result["decision_provider"]       = _decision.provider
        result["planner_required"]        = _decision.planner_required
        result["decision_confidence"]     = _decision.confidence
        result["decision_time_ms"]        = _decision.decision_time_ms
        # Autonomous Planner metadata (Phase 3 — observational)
        result["plan_mode"]               = _plan.metadata.get("mode", "unknown")
        result["plan_steps"]              = _plan.estimated_steps
        result["plan_confidence"]         = _plan.confidence
        result["plan_requires_confirm"]   = _plan.requires_confirmation
        result["plan_duration_s"]         = _plan.estimated_duration
        result["plan_summary"]            = _plan.summary
        # Execution Monitor metadata (Phase 4 — observational)
        result["session_id"]              = _em_session.session_id
        result["exec_status"]             = _em_session.status.value
        result["exec_progress"]           = _em_session.progress
        result["exec_retry_count"]        = _em_session.retry_count
        result["exec_failed_steps"]       = _em_session.failed_steps
        result["exec_duration_s"]         = _em_session.duration

        # ── Step 6: Update context from execution result ──────────────────
        self.context.update_from_result(result)

        # ── Step 7: Record in runtime history ────────────────────────────
        self._history.append({
            "command":  command,
            "status":   result["status"],
            "steps":    len(executable),
            "elapsed":  result.get("elapsed_s", 0),
        })

        # ── Step 8: Record behavioral events in long-term memory ──────────
        if result["status"] in ("success", "partial"):
            for step in executable:
                action = step.get("action", "")
                params = step.get("params", {})
                if action == "open_application":
                    self.memory.record_behavior({
                        "type": "app_launch",
                        "name": params.get("app_name", ""),
                    })
                elif action in ("open_website", "navigate"):
                    self.memory.record_behavior({
                        "type": "site_visit",
                        "url":  params.get("url", ""),
                    })
                elif action in ("google_search", "youtube_search"):
                    self.memory.record_behavior({
                        "type":  "search",
                        "query": params.get("query", ""),
                    })

        # ── Step 9: Record to RoutineEngine (behavioral log + recording mode) ─
        self.routine.record_action(command, executable, result)

        # ── Step 10: User Intelligence observation (Phase 13) ────────────────
        # Non-blocking: any failure is silently discarded — learning NEVER
        # delays or breaks the user's command.
        # Real wall-clock timestamp is passed so hour/weekday distributions
        # and confidence decay calculations are accurate.
        _ui_ts = time.time()
        try:
            self.learning_engine.observe(
                command   = command,
                intent    = str(result.get("intent", "")),
                result    = result,
                timestamp = _ui_ts,
            )
        except Exception:
            pass  # user intelligence errors are always non-fatal

        return result

    def run_workflow(self, workflow: Workflow, name: str = "Manual Workflow") -> Result:
        """Execute a pre-built workflow dict list directly (bypasses parser)."""
        return self.engine.run(workflow, workflow_name=name)

    def shutdown(self) -> None:
        """Cleanly close browser, stop conversation manager, and free resources."""
        if getattr(self, "conversation_manager", None) is not None:
            try:
                self.conversation_manager.shutdown()
            except Exception as _cm_shut_exc:
                import logging
                logging.getLogger("orbit").debug("[Runtime] conversation_manager shutdown error: %s", _cm_shut_exc)
        self.engine.shutdown()

    def submit_cli_turn(self, text: str, timeout: float = 120.0) -> Optional[Any]:
        """
        Submit an interactive CLI turn to ConversationManager.

        Submits via self.conversation_manager.submit_turn(text=text, source="text", voice=False, ...)
        and blocks on a threading.Event until the worker finishes or timeout expires.
        Returns the ConversationTurnResult (or None if timed out / failed).
        """
        return _submit_cli_turn(self, text, timeout=timeout)

    @property
    def history(self) -> List[Dict[str, Any]]:
        return list(self._history)

    # ── Debug helpers ─────────────────────────────────────────────────────────

    def _log_parse(
        self, command: str, workflow: Workflow, ms: float, source: str = "NLPParser"
    ) -> None:
        print(dim(f"\n  [DEBUG] [{source}] Parsed {len(workflow)} step(s) in {ms}ms"))
        for i, s in enumerate(workflow, 1):
            intent = s.get("meta", {}).get("intent", "?")
            conf   = s.get("meta", {}).get("confidence", 0)
            print(dim(f"  [DEBUG]  {i}. {s['module']}.{s['action']}"
                      f"  intent={intent}  conf={conf:.0%}"
                      f"  params={json.dumps(s['params'])}"))
        print()


def _submit_cli_turn(runtime: Any, text: str, timeout: float = 120.0) -> Optional[Any]:
    """
    Route an interactive CLI text turn through ConversationManager.

    Parameters
    ----------
    runtime : ORBITRuntime
        The active runtime instance.
    text : str
        The raw user input string.
    timeout : float
        Maximum wait time in seconds for the ConversationManager worker.

    Returns
    -------
    ConversationTurnResult | None
        The result of the conversation turn, or None on failure/timeout.
    """
    if not text or not text.strip():
        return None

    cm = getattr(runtime, "conversation_manager", None)
    if cm is None:
        return None

    import threading
    done_event = threading.Event()
    result_holder = [None]

    def _on_result(turn_result: Any) -> None:
        result_holder[0] = turn_result
        done_event.set()

    try:
        enqueued = cm.submit_turn(
            text=text.strip(),
            source="text",
            voice=False,
            result_callback=_on_result,
        )
    except Exception as exc:
        import logging
        logging.getLogger("orbit.cli").warning("[CLI] submit_turn() raised: %s", exc)
        return None

    if not enqueued:
        import logging
        logging.getLogger("orbit.cli").warning("[CLI] ConversationManager request queue full.")
        return None

    finished = done_event.wait(timeout=max(1.0, float(timeout)))
    if not finished:
        import logging
        logging.getLogger("orbit.cli").warning("[CLI] Turn timed out after %.1fs", timeout)
        return None

    return result_holder[0]


# ══════════════════════════════════════════════════════════════════════════════
# Terminal output helpers
# ══════════════════════════════════════════════════════════════════════════════

def _print_banner() -> None:
    print()
    print(bold(cyan("  ╔══════════════════════════════════════════════╗")))
    print(bold(cyan("  ║          NEMO   AI  Assistant  v1.0          ║")))
    print(bold(cyan("  ║   NLP → Workflow → Execution  Pipeline       ║")))
    print(bold(cyan("  ╚══════════════════════════════════════════════╝")))
    print()
    print(dim("  Type a command in plain English, or try:"))
    print(dim("  'help'  'history'  'debug'  'quit'"))
    print()


def _print_workflow_preview(workflow: Workflow) -> None:
    """Show the parsed steps before execution."""
    executable = [s for s in workflow if s.get("module") != "unknown"]
    if not executable:
        return
    print(dim(f"\n  ┌─ Workflow  ({len(executable)} step(s)) ─────────────────────────"))
    for i, s in enumerate(executable, 1):
        label  = s.get("label", f"{s['module']}.{s['action']}")
        module = s.get("module", "?")
        icon   = {"browser": "🌐", "system": "⚙", "file": "📁"}.get(module, "▸")
        print(dim(f"  │  {i}. {icon}  {label}"))
    print(dim("  └────────────────────────────────────────────────"))
    print()


def _print_result(result: Result) -> None:
    """Pretty-print a workflow execution result."""
    status  = result.get("status", "error")
    message = result.get("message", "")
    passed  = result.get("steps_passed",  0)
    failed  = result.get("steps_failed",  0)
    skipped = result.get("steps_skipped", 0)
    elapsed = result.get("elapsed_s",     0)
    parse_t = result.get("parse_ms",      0)

    icon = green("✔") if status == "success" else (yellow("~") if status == "partial" else red("✘"))

    print(f"\n  {icon}  {bold(status.upper())} — {message}")
    print(dim(f"     steps: {passed} passed  {failed} failed  {skipped} skipped  "
              f"│  parse {parse_t}ms  exec {elapsed:.2f}s"))

    step_results = result.get("results", [])
    if step_results:
        print()
        for i, r in enumerate(step_results, 1):
            s_status = r.get("status", "?")
            label    = r.get("label", f"Step {i}")
            if s_status == "success":
                tag = green("+")
            elif s_status == "failed":
                tag = red("✘")
            else:
                tag = yellow("-")
            print(f"     [{tag}] {label}")
            if s_status == "failed":
                print(red(f"          ↳ {r.get('message', '')}"))
    print()


def _print_warning(msg: str) -> None:
    print(yellow(f"  ⚠  {msg}"))


def _print_plan_debug(
    planner: "AgentPlanner",
    ctx: "ContextEngine",
    goal: str,
    task_planner: Optional["TaskPlanner"] = None,
) -> None:
    """Pretty-print AgentPlanner debug output, with TaskPlanner fallback."""
    if not goal:
        print(yellow("\n  Usage: plan <goal>\n"))
        return

    result = planner.plan(goal, ctx.snapshot())
    print()
    print(bold(cyan(f"  [PLANNER]  Goal: \"{goal}\"")))
    print(dim("  " + "─" * 56))

    if result is None or result.confidence == "LOW":
        if result is None:
            print(yellow("  AgentPlanner: no sub-goals recognised — trying TaskPlanner…"))
        else:
            print(yellow(f"  AgentPlanner: LOW confidence ({result.score:.2f}) — trying TaskPlanner…"))
        print()

        # Fall through to TaskPlanner if available
        if task_planner is not None:
            _print_task_plan_debug(task_planner, goal, ctx)
        else:
            print(dim("  → NLPWorkflowParser will handle this command.\n"))
        return

    # Confidence badge colour
    conf_col = green if result.confidence == "HIGH" else (
        yellow if result.confidence == "MEDIUM" else red
    )
    print(f"  Sub-goals  :  {len(result.sub_goals)}   "
          f"{dim(str(result.sub_goals))}")
    print(f"  Confidence :  {conf_col(result.confidence)}  "
          f"{dim(f'(score {result.score:.2f})')}")
    print(f"  Tools used :  {cyan(', '.join(result.tools_used)) if result.tools_used else dim('none')}")
    print()

    # Step-by-step breakdown
    for i, (step, tool) in enumerate(
        zip(result.workflow, result.tools_used), start=1
    ):
        module = step.get("module", "?")
        action = step.get("action", "?")
        params = step.get("params", {})
        icon   = {"browser": "🌐", "system": "⚙", "file": "📁"}.get(module, "▸")
        print(f"  {bold(f'Step {i}')}  {icon}  {cyan(action)}")
        print(f"    params  : {json.dumps(params, ensure_ascii=False)}")

    # Reasoning trace
    if result.reasoning:
        print()
        print(dim("  Reasoning:"))
        for line in result.reasoning:
            print(dim(f"    {line}"))

    # Workflow JSON
    clean = [{"module": s["module"], "action": s["action"], "params": s["params"]}
             for s in result.workflow]
    print()
    print(dim("  Workflow JSON (ready for TaskAutomationEngine):"))
    print("  " + json.dumps(clean, indent=2, ensure_ascii=False).replace("\n", "\n  "))

    if result.confidence == "LOW":
        print()
        print(yellow("  ⚠  LOW confidence — NEMO will use NLP parser fallback instead."))
    print()


def _print_context(ctx: "ContextEngine") -> None:
    """Pretty-print the current ContextEngine snapshot."""
    snap = ctx.snapshot()
    searches = ctx.get_recent_searches(5)
    history  = ctx.get_history(5)

    print()
    print(bold("  Session Context"))
    print(dim("  " + "─" * 54))

    def row(label: str, value: object) -> None:
        val = str(value) if value is not None else dim("(none)")
        print(f"  {cyan(label+':'):<28} {val}")

    row("Last app",           snap["last_app"])
    row("Last website",       snap["last_website"])
    row("Last search",        snap["last_search"])
    row("Active browser URL", snap["active_browser_url"])
    row("Profile URL",        snap.get("profile_url"))
    row("Commands this session", snap["history_count"])

    if searches:
        print()
        print(dim("  Recent searches:"))
        for q in searches:
            print(f"    {dim('•')} {q}")

    if history:
        print()
        print(dim("  Recent commands:"))
        for h in history:
            import datetime
            ts  = datetime.datetime.fromtimestamp(h["timestamp"]).strftime("%H:%M:%S")
            s   = h["status"]
            col = green if s == "success" else (yellow if s == "partial" else red)
            print(f"    {dim(ts)}  {col(f'[{s[:1].upper()}]')}  {h['command'][:46]}")
    print()


def _print_history(history: List[Dict[str, Any]]) -> None:
    if not history:
        print(dim("  No commands in this session yet.\n"))
        return
    print()
    print(bold("  Command History"))
    print(dim("  " + "─" * 54))
    for i, h in enumerate(history, 1):
        status  = h["status"]
        colour  = green if status == "success" else (yellow if status == "partial" else red)
        elapsed = h["elapsed"]
        steps   = h["steps"]
        print(f"  {dim(str(i)+'.'):5} {colour(f'[{status[:1].upper()}]')} "
              f"{h['command'][:46]:<46} "
              f"{dim(f'{steps}step(s) {elapsed:.1f}s')}")
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Context routing debug  (invoked by 'context_debug <command>' CLI command)
# ══════════════════════════════════════════════════════════════════════════════

def _run_context_routing_debug(runtime: "ORBITRuntime", command: str) -> None:
    """
    Show the full routing trace for *command* without executing it.

    Printed fields
    --------------
      Detected intent   — NLP parser intent key (e.g. context_project)
      Selected tool     — canonical tool name in ToolRegistry (e.g. context_project)
      Selected module   — workflow module (e.g. context / browser / system)
      Selected action   — workflow action  (e.g. detect_active_project)
      Execution path    — which dispatcher would handle this step
      Planner route     — AgentPlanner confidence + intent override
    """
    norm = command.strip().lower()

    print()
    print(bold(cyan("  ╔══════════════════════════════════════════════════╗")))
    print(bold(cyan(f"  ║  context_debug: {command[:33]:<33} ║")))
    print(bold(cyan("  ╚══════════════════════════════════════════════════╝")))
    print()

    # ── 1. NLP Parser trace ───────────────────────────────────────────────
    try:
        nlp_steps = runtime.parser.parse(norm)
        for i, step in enumerate(nlp_steps, 1):
            m   = step.get("module", "?")
            a   = step.get("action", "?")
            meta = step.get("meta", {})
            intent = meta.get("intent", "?")
            conf   = meta.get("confidence", 0.0)
            tag_colour = green if m == "context" else (red if m in ("vision", "unknown") else yellow)

            # ── Tool registry lookup ──────────────────────────────────────
            tool_name = "?"
            tool_cat  = "?"
            try:
                matched = runtime.registry.search_tools(
                    f"{m} {a}", limit=1
                )
                if matched:
                    tool_name = matched[0].name
                    tool_cat  = matched[0].category.value
                else:
                    # Direct lookup by action name (fallback)
                    for t in runtime.registry.list_tools():
                        if t.module == m and t.action == a:
                            tool_name = t.name
                            tool_cat  = t.category.value
                            break
            except Exception:
                pass
            tool_str = f"{tool_name}  (category: {tool_cat})"
            tool_colour = green if tool_cat == "context" else (red if tool_cat in ("vision", "unknown") else yellow)

            print(f"  {dim('NLP Parser:')}")
            print(f"    Detected intent  → {tag_colour(intent)}")
            print(f"    Selected tool    → {tool_colour(tool_str)}")
            print(f"    Selected module  → {tag_colour(m)}")
            print(f"    Selected action  → {tag_colour(a)}")
            print(f"    NLP confidence   → {conf:.0%}")
    except Exception as exc:
        print(red(f"  [NLP] Error: {exc}"))

    print()

    # ── 2. AgentPlanner trace ─────────────────────────────────────────────
    try:
        ctx_snap = runtime.context.snapshot()
        plan = runtime.planner.plan(norm, ctx_snap)
        if plan is None:
            print(f"  {dim('AgentPlanner:')}  {yellow('No tools matched — would fall back to NLP')}")
        else:
            print(f"  {dim('AgentPlanner:')}")
            print(f"    Confidence       → {green(plan.confidence) if plan.confidence != 'LOW' else red(plan.confidence)}")
            print(f"    Score            → {plan.score:.3f}")
            print(f"    Tools used       → {plan.tools_used}")
            print(f"    Sub-goals        → {plan.sub_goals}")
            for step in plan.workflow:
                m = step.get("module", "?")
                a = step.get("action", "?")
                tag_colour = green if m == "context" else (red if m in ("vision", "unknown") else yellow)
                print(f"    Workflow step    → {tag_colour(f'{m}.{a}')}")
    except Exception as exc:
        print(red(f"  [PLANNER] Error: {exc}"))

    print()

    # ── 3. Execution path ─────────────────────────────────────────────────
    try:
        nlp_steps = runtime.parser.parse(norm)
        print(f"  {dim('Execution path:')}")
        for step in nlp_steps:
            m = step.get("module", "?")
            a = step.get("action", "?")
            if m == "context":
                path = green("OrbitContextEngine._call_context()  ✓ CORRECT")
            elif m == "browser":
                path = yellow("BrowserAutomation._call_browser()")
            elif m == "system":
                path = yellow("SystemControl._call_system()")
            elif m == "vision":
                path = red("VisionSystem._call_vision()  ← WRONG for context commands")
            elif m == "file":
                path = yellow("FileManager._call_file()")
            else:
                path = red("UNROUTED — falls to error")
            print(f"    {m}.{a}")
            print(f"    → {path}")
    except Exception as exc:
        print(red(f"  [EXEC PATH] Error: {exc}"))

    print()


# ══════════════════════════════════════════════════════════════════════════════
# Context Engine diagnostics  (invoked by 'context_test' CLI command)
# ══════════════════════════════════════════════════════════════════════════════

def _run_context_engine_diagnostics(engine: "OrbitContextEngine") -> None:
    """
    Run all Context Engine diagnostic checks and pretty-print results.

    Checks
    ------
      [1] Context Engine loaded
      [2] NLP integration
      [3] Planner integration
      [4] Memory integration
      [5] History integration
      [6] Context summary generation
      [7] Recommendation engine
    """
    from core.context_engine import ContextReport, ActivitySnapshot

    results: list = []   # [(label, passed: bool, detail: str)]

    def _check(label: str, fn) -> None:
        try:
            fn()
            results.append((label, True, ""))
        except AssertionError as exc:
            results.append((label, False, str(exc)))
        except Exception as exc:
            results.append((label, False, f"{type(exc).__name__}: {exc}"))

    # ── 1. Context Engine loaded ──────────────────────────────────────────────
    def _check_loaded():
        assert engine is not None, "context_engine is None"
        for method in (
            "detect_current_activity", "detect_active_project",
            "summarize_context", "get_recent_actions", "suggest_next_actions",
            "register_planner_state", "build_planner_context",
        ):
            assert callable(getattr(engine, method, None)), (
                f"Missing or non-callable method: {method}"
            )

    _check("Context Engine loaded", _check_loaded)

    # ── 2. NLP integration ────────────────────────────────────────────────────
    def _check_nlp():
        from core.nlp_workflow_parser import NLPWorkflowParser
        parser = NLPWorkflowParser()
        for cmd in ("what am i doing", "open github", "search AI news"):
            steps = parser.parse(cmd)
            assert isinstance(steps, list) and len(steps) > 0, (
                f"NLP returned empty workflow for: {cmd!r}"
            )
            assert all("module" in s and "action" in s for s in steps), (
                f"Workflow step missing required keys for: {cmd!r}"
            )

    _check("NLP integration", _check_nlp)

    # ── 3. Planner integration ────────────────────────────────────────────────
    def _check_planner():
        old_history = list(engine._planner_history)
        try:
            engine.register_planner_state({
                "goal": "_diag_test_", "confidence": "HIGH",
                "score": 0.9, "tools_used": [], "sub_goals": [],
            }, source="context_test")
            ps = engine._current_planner_state()
            assert ps is not None, "Planner state is None after registration"
            assert ps.confidence == "HIGH", (
                f"Expected HIGH confidence, got {ps.confidence}"
            )
            ctx = engine.build_planner_context()
            assert isinstance(ctx, dict), "build_planner_context() did not return a dict"
            assert "active_app" in ctx, "active_app missing from planner context"
        finally:
            engine._planner_history[:] = old_history

    _check("Planner integration", _check_planner)

    # ── 4. Memory integration ─────────────────────────────────────────────────
    def _check_memory():
        report = engine.summarize_context()
        assert isinstance(report.memory_snapshot, dict), (
            "memory_snapshot is not a dict"
        )

    _check("Memory integration", _check_memory)

    # ── 5. History integration ────────────────────────────────────────────────
    def _check_history():
        actions = engine.get_recent_actions(10)
        assert isinstance(actions, list), "get_recent_actions() did not return a list"
        for a in actions:
            assert hasattr(a, "command"), "ActionEntry missing 'command' field"
            assert isinstance(a.command, str), "'command' field is not a string"

    _check("History integration", _check_history)

    # ── 6. Context summary generation ────────────────────────────────────────
    def _check_summary():
        report = engine.summarize_context()
        assert isinstance(report, ContextReport), (
            f"Expected ContextReport, got {type(report)}"
        )
        assert isinstance(report.headline, str) and len(report.headline) > 5, (
            "Headline is empty or too short"
        )
        assert report.headline.endswith("."), (
            f"Headline does not end with period: {report.headline!r}"
        )
        assert isinstance(report.activity, ActivitySnapshot), (
            "report.activity is not an ActivitySnapshot"
        )

    _check("Context summary generation", _check_summary)

    # ── 7. Recommendation engine ──────────────────────────────────────────────
    def _check_recommendations():
        hints = engine.suggest_next_actions()
        assert isinstance(hints, list), "suggest_next_actions() did not return a list"
        assert len(hints) <= 5, f"Too many suggestions returned: {len(hints)}"
        for h in hints:
            assert isinstance(h, str), f"Suggestion is not a string: {h!r}"

    _check("Recommendation engine", _check_recommendations)

    # ── Pretty-print report ───────────────────────────────────────────────────
    passed_count = sum(1 for _, ok, _ in results if ok)
    failed_count = len(results) - passed_count

    print()
    print(bold(cyan("  ╔══════════════════════════════════════════════════╗")))
    print(bold(cyan("  ║     NEMO Context Engine — Diagnostic Report     ║")))
    print(bold(cyan("  ╚══════════════════════════════════════════════════╝")))
    print()

    for label, ok, detail in results:
        tag = green("[PASS]") if ok else red("[FAIL]")
        print(f"  {tag} {label}")
        if detail:
            print(red(f"       ↳ {detail}"))

    print()
    summary_colour = green if failed_count == 0 else red
    print(summary_colour(
        f"  Result: {passed_count}/{len(results)} checks passed"
        + ("  ·  All systems nominal" if failed_count == 0
           else f"  ·  {failed_count} failed")
    ))
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Tool registry helpers
# ══════════════════════════════════════════════════════════════════════════════
_RISK_COLOUR = {
    "SAFE":      "92",   # green
    "DANGEROUS": "93",   # yellow
    "CRITICAL":  "91",   # red
}
_CAT_ICON = {
    "browser":    "[B]",
    "system":     "[S]",
    "file":       "[F]",
    "automation": "[A]",
    "ai":         "[AI]",
}


def _risk_tag(risk: str) -> str:
    code = _RISK_COLOUR.get(risk, "0")
    return _c(code, f"[{risk}]")


def _print_tools(registry: "ToolRegistry") -> None:
    """Pretty-print all tools grouped by category."""
    stats = registry.stats()
    print()
    print(bold(cyan("  NEMO Tool Registry")))
    print(dim("  " + "-" * 60))
    print(dim(f"  {stats['total']} tools registered  |  "
              f"categories: {', '.join(registry.list_categories())}"))
    print()

    current_cat = None
    for tool in registry.list_tools():
        if tool.category.value != current_cat:
            current_cat = tool.category.value
            icon = _CAT_ICON.get(current_cat, "[?]")
            print(bold(f"  {icon}  {current_cat.upper()}"))
            print(dim("  " + "-" * 56))

        risk  = _risk_tag(tool.risk.value)
        alias = ("  aliases: " + ", ".join(tool.aliases[:3])) if tool.aliases else ""
        print(f"    {cyan(tool.name):<30} {risk:<22} {dim(tool.description[:42])}")
    print()
    print(dim("  Type  'tool <name>'  to inspect any tool."))
    print(dim("  Type  'search tools <query>'  to search."))
    print()


def _print_tool_detail(registry: "ToolRegistry", name: str) -> None:
    """Pretty-print a single tool definition."""
    tool = registry.get_tool(name)
    if tool is None:
        # Try search as fallback
        results = registry.search_tools(name, limit=3)
        print(yellow(f"\n  Tool {name!r} not found."))
        if results:
            print(dim("  Did you mean:"))
            for r in results:
                print(dim(f"    - {r.name}"))
        print()
        return

    print()
    print(bold(cyan(f"  Tool: {tool.name}")))
    print(dim("  " + "-" * 56))

    def row(label: str, value: str) -> None:
        print(f"  {cyan(label + ':'):<22} {value}")

    row("Module",      tool.module)
    row("Action",      tool.action)
    row("Category",    tool.category.value)
    row("Risk",        _risk_tag(tool.risk.value))
    row("Description", tool.description)

    if tool.params:
        print()
        print(dim("  Parameters:"))
        for p in tool.params:
            req = "required" if p.required else f"optional (default={p.default!r})"
            print(f"    {cyan(p.name):<18} {p.type:<8} {req}")
            if p.description:
                print(dim(f"    {'':18} {p.description}"))
    else:
        print(dim("  Parameters:   none"))

    if tool.aliases:
        print()
        print(dim("  Aliases:  ") + ", ".join(tool.aliases))

    if tool.examples:
        print()
        print(dim("  Examples:"))
        for ex in tool.examples:
            print(dim(f"    > {ex}"))
    print()


def _print_tool_search(registry: "ToolRegistry", query: str) -> None:
    """Pretty-print tool search results."""
    if not query:
        print(yellow("\n  Usage:  search tools <query>\n"))
        return

    results = registry.search_tools(query)
    print()
    print(bold(f"  Search: {query!r}  ({len(results)} result(s))"))
    print(dim("  " + "-" * 56))
    if not results:
        print(dim("  No tools matched."))
    else:
        for tool in results:
            risk = _risk_tag(tool.risk.value)
            print(f"    {cyan(tool.name):<30} {risk:<22} {dim(tool.description[:42])}")
    print()



# ══════════════════════════════════════════════════════════════════════════════
# App discovery print helpers
# ══════════════════════════════════════════════════════════════════════════════

def _print_apps(discovery: "ApplicationDiscovery", type_filter: Optional[str] = None) -> None:  # type: ignore[name-defined]
    """Pretty-print the application registry."""
    items = discovery.list_apps(type_filter=type_filter, limit=200)
    stats = discovery.stats()

    flt_label = f" (filter: {type_filter})" if type_filter else ""
    print()
    print(bold(cyan(f"  NEMO App Registry{flt_label}")))
    print(dim("  " + "-" * 60))
    print(dim(f"  {stats['total']} total  |  "
              + "  ".join(f"{t}: {n}" for t, n in sorted(stats["by_type"].items()))))
    print()

    _TYPE_ICON = {"exe": "⚙", "uwp": "📦", "lnk": "🔗"}
    for key, entry in items:
        icon    = _TYPE_ICON.get(entry.get("type", ""), "▸")
        display = entry.get("display", key)
        detail  = entry.get("path") or entry.get("appid") or ""
        print(f"  {icon}  {cyan(display):<32} {dim(detail[:52])}")
    print()


def _print_app_search(discovery: "ApplicationDiscovery", query: str) -> None:  # type: ignore[name-defined]
    """Pretty-print a fuzzy app search result."""
    if not query:
        print(yellow("\n  Usage: find app <name>\n"))
        return

    entry = discovery.search_app(query)
    print()
    if entry is None:
        print(yellow(f"  No app found matching {query!r}."))
        print(dim("  Tip: run 'refresh apps' to rescan your installed apps."))
    else:
        _TYPE_ICON = {"exe": "⚙", "uwp": "📦", "lnk": "🔗"}
        icon    = _TYPE_ICON.get(entry.get("type", ""), "▸")
        display = entry.get("display", entry.get("key", query))
        print(bold(f"  {icon}  {display}"))
        print(dim("  " + "-" * 44))
        for k, v in entry.items():
            if k not in ("display",):
                print(f"  {cyan(k+':'):<14} {v}")
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Memory print helper
# ══════════════════════════════════════════════════════════════════════════════

def _print_memories(memory: "MemoryEngine") -> None:
    """Pretty-print all long-term memories grouped by category."""
    data = memory.list_memories()

    print()
    print(bold(cyan("  NEMO Long-Term Memory")))
    print(dim("  " + "─" * 56))

    _CAT_ICONS = {
        "preferences": "⚙ ",
        "locations":   "📁",
        "aliases":     "🔗",
        "custom":      "📝",
    }

    any_stored = False
    for cat in ("preferences", "locations", "aliases", "custom"):
        items = data.get(cat, {})
        if not items:
            continue
        any_stored = True
        icon = _CAT_ICONS.get(cat, "▸ ")
        print(bold(f"\n  {icon}  {cat.upper()}"))
        print(dim("  " + "─" * 44))
        for k, v in items.items():
            print(f"    {cyan(k):<28} {v}")

    # Behavioral stats
    behavior = data.get("behavior", {})
    top_apps  = memory.top_apps(5)
    top_sites = memory.top_sites(5)
    searches  = memory.recent_searches(5)

    if top_apps or top_sites or searches:
        any_stored = True
        print(bold(f"\n  📊  BEHAVIOR"))
        print(dim("  " + "─" * 44))
        if top_apps:
            print(dim("  Most launched apps:"))
            for name, cnt in top_apps:
                print(f"    {cyan(name):<28} {cnt}x")
        if top_sites:
            print(dim("  Most visited sites:"))
            for domain, cnt in top_sites:
                print(f"    {cyan(domain):<28} {cnt}x")
        if searches:
            print(dim("  Recent searches:"))
            for q in searches:
                print(f"    {dim('•')} {q}")

    if not any_stored:
        print(dim("\n  No memories stored yet."))
        print(dim("  Try: 'my editor is vscode'  or  'remember that my coding folder is D:/Projects'\n"))
    else:
        print()
        print(dim("  Use 'forget <key>' to remove a memory."))

    print()


def _normalise_routine_name(name: str) -> str:
    """'Morning Routine' → 'morning_routine'  (mirrors RoutineEngine internal logic)."""
    import re as _re
    return _re.sub(r"[\s\-]+", "_", name.strip().lower())


def _print_routines(routine) -> None:
    """Pretty-print all saved routines with stats."""
    from core.routine_engine import RoutineEngine
    routines = routine.list_routines()

    print()
    print(bold(cyan("  NEMO Saved Routines")))
    print(dim("  " + "─" * 56))

    if not routines:
        print(dim("  No routines saved yet."))
        print(dim("  Try: 'create routine morning'  then run commands,  then 'stop recording'"))
    else:
        for info in routines:
            last = info.last_run[:10] if info.last_run else "never"
            print(
                f"  {cyan(info.name):<36}"
                f"  {info.step_count} step(s)  "
                f"  run {info.run_count}×  "
                f"  last: {last}"
            )
            if info.description:
                print(dim(f"      {info.description}"))

    # Show analytics inline
    top_apps  = routine.top_apps(3)
    top_sites = routine.top_sites(3)
    log_count = len(routine.get_action_log(limit=9999))

    if log_count > 0:
        print(bold(f"\n  📊  BEHAVIORAL ANALYTICS  ({log_count} actions logged)"))
        print(dim("  " + "─" * 44))
        if top_apps:
            print(dim("  Top apps:"))
            for app, cnt in top_apps:
                print(f"    {cyan(app):<28} {cnt}×")
        if top_sites:
            print(dim("  Top sites:"))
            for site, cnt in top_sites:
                print(f"    {cyan(site):<28} {cnt}×")

    if routine.is_recording():
        rname = routine.get_recording_name()
        steps = len(routine._recording_steps)
        print(f"\n  🔴  {yellow(f'Recording: {rname!r}  ({steps} step(s) captured so far)')}")
        print(dim("  Type 'stop recording' to save.\n"))
    else:
        print()

    print(dim("  Commands: 'create routine <name>'  |  'run <name>'  |  'delete routine <name>'"))
    print()

# ══════════════════════════════════════════════════════════════════════════════
# TaskPlanner CLI helpers
# ══════════════════════════════════════════════════════════════════════════════

def _print_task_plan_debug(
    tp: "TaskPlanner",
    goal: str,
    ctx: "ContextEngine",
) -> None:
    """Dry-run TaskPlanner: show full analysis + generated plan without executing."""
    if not goal:
        print(yellow("\n  Usage: tplan <goal>\n"))
        return

    print()
    print(bold(cyan(f"  [TASK PLANNER]  Goal: \"{goal}\"")))
    print(dim("  " + "─" * 60))

    # Analyze
    analysis = tp.analyze_goal(goal)
    comp_col = green if analysis.complexity.value == "SIMPLE" else (
        yellow if analysis.complexity.value == "COMPOUND" else red
    )
    print(f"  Complexity  :  {comp_col(analysis.complexity.value)}")
    print(f"  Sub-goals   :  {len(analysis.sub_goals)}   {dim(str(analysis.sub_goals))}")
    print(f"  Intents     :  {cyan(', '.join(analysis.intent_tags)) if analysis.intent_tags else dim('none')}")

    if analysis.routine_match:
        print(f"  Routine     :  {green(analysis.routine_match)}  {dim('(matched saved routine)')}")

    if analysis.memory_hints:
        print()
        print(dim("  Memory hints:"))
        for k, v in analysis.memory_hints.items():
            print(f"    {cyan(k):<28} {v}")

    if analysis.has_destructive:
        print()
        for flag in analysis.safety_flags:
            print(f"  {red('⚠')}  {flag}")

    # Generate + optimize
    steps, plan_source = tp.generate_plan(goal, ctx.snapshot(), analysis)
    steps              = tp.optimize_plan(steps, analysis)
    ok, warnings       = tp.validate_plan(steps)

    print()
    src_col = green if plan_source in ("routine", "memory") else yellow
    print(f"  Plan source :  {src_col(plan_source)}")
    print(f"  Steps       :  {len(steps)}")
    print(f"  Validation  :  {green('PASS') if ok else red('BLOCKED')}")

    if warnings:
        for w in warnings:
            print(dim(f"    ⚠ {w}"))

    if steps:
        print()
        print(dim("  ┌─ Generated Workflow ─────────────────────────────────────"))
        for s in steps:
            ws     = s.workflow_step
            icon   = {"browser": "🌐", "system": "⚙", "file": "📁"}.get(ws.get("module", ""), "▸")
            crit   = "" if s.is_critical else dim("  [non-critical]")
            fb     = dim("  [has fallback]") if s.fallback_step else ""
            print(dim(f"  │  {s.index+1}. {icon}  {s.description}{crit}{fb}"))
            print(dim(f"  │     {ws.get('module')}.{ws.get('action')}  "
                      f"{json.dumps(ws.get('params', {}), ensure_ascii=False)}"))
        print(dim("  └────────────────────────────────────────────────────────"))

    if not ok:
        print()
        print(red("  ⚠  Plan is BLOCKED by safety validation. Use 'execute' only after review."))
    elif not steps:
        print()
        print(yellow("  No executable steps could be generated."))

    print()


def _run_task_planner(
    tp: "TaskPlanner",
    goal: str,
    ctx: "ContextEngine",
) -> None:
    """Run TaskPlanner full autonomous execution and pretty-print the result."""
    print()
    print(cyan(f"  [PLANNER] ► Executing goal: \"{goal}\""))
    print(dim("  " + "─" * 60))

    result = tp.execute_plan(goal, context_snapshot=ctx.snapshot())

    status_col = green if result.status == PlanStatus.SUCCESS else (
        yellow if result.status == PlanStatus.PARTIAL else red
    )
    src_col = green if result.plan_source in ("routine", "memory") else yellow

    print(f"\n  {status_col(f'[{result.status.value.upper()}]')}  {result.message}")
    print(dim(f"  Source: {result.plan_source}  │  "
              f"Steps: {len(result.steps)}  │  "
              f"Elapsed: {result.elapsed_s:.2f}s"))

    if result.steps:
        print()
        for s in result.steps:
            if s.status == StepStatus.DONE:
                tag = green("✔")
            elif s.status == StepStatus.FAILED:
                tag = red("✘")
            elif s.status == StepStatus.SKIPPED:
                tag = dim("–")
            else:
                tag = yellow("~")
            retry_note = f"  {dim(f'({s.retry_count} retries)')}" if s.retry_count else ""
            print(f"     [{tag}] {s.description}{retry_note}")

    if result.analysis.memory_hints:
        print()
        print(dim("  Memory applied:"))
        for k, v in result.analysis.memory_hints.items():
            print(dim(f"    {k} = {v}"))

    print()


def _print_plans(tp: "TaskPlanner") -> None:
    """Pretty-print stored TaskPlanner plan history."""
    plans = tp.load_plans(limit=20)
    stats = tp.plan_stats()

    print()
    print(bold(cyan("  NEMO Plan History")))
    print(dim("  " + "─" * 60))

    if stats.get("total", 0) > 0:
        by_status = stats.get("by_status", {})
        print(dim(
            f"  Total: {stats['total']}  │  "
            f"success={by_status.get('success', 0)}  "
            f"partial={by_status.get('partial', 0)}  "
            f"failed={by_status.get('failed', 0)}  "
            f"│  avg {stats.get('avg_elapsed', 0):.2f}s"
        ))
        print()

    if not plans:
        print(dim("  No plans stored yet."))
        print(dim("  Try: 'execute setup coding workspace'  or  'execute research AI news'\n"))
        return

    for p in plans:
        s = p.get("status", "?")
        col = green if s == "success" else (yellow if s == "partial" else red)
        ts  = p.get("timestamp", "")[:16]
        src = dim(f"[{p.get('plan_source', '?')}]")
        steps_info = dim(
            f"{p.get('steps_passed', 0)}/{p.get('steps_total', 0)} steps"
        )
        print(
            f"  {col(f'[{s[:1].upper()}]')}  "
            f"{dim(ts)}  "
            f"{p.get('goal', '')[:46]:<46}  "
            f"{src}  {steps_info}"
        )

    print()
    print(dim("  Use 'execute <goal>' to run a new autonomous plan."))
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Context Awareness print helper
# ══════════════════════════════════════════════════════════════════════════════

def _print_awareness(awareness: "ContextAwarenessEngine", *, show_project: bool = True) -> None:
    """Pretty-print a ContextSummary in the ORBIT style."""
    try:
        summary = awareness.summarize_context()
    except Exception as exc:
        print(red(f"\n  [AWARENESS] Failed to build context: {exc}\n"))
        return

    print()
    print(bold(cyan("  ┌─ NEMO Situational Awareness ────────────────────────────")))
    print(bold(f"  │  {summary.headline}"))
    print(dim(  "  └────────────────────────────────────────────────────────────"))

    act = summary.activity
    print()
    print(bold("  Current Activity"))
    print(dim("  " + "─" * 50))

    def row(label: str, value: object) -> None:
        val = str(value) if value is not None else dim("(none)")
        print(f"  {cyan(label + ':'):<28} {val}")

    row("App",          act.app)
    row("Task",         act.task)
    row("Content type", act.content_type)
    if act.window_title:
        row("Window title", act.window_title[:60])
    if act.browser_url:
        row("Browser URL",  act.browser_url[:60])
    row("Confidence",   f"{act.confidence:.0%}")

    if show_project and summary.project:
        proj = summary.project
        print()
        print(bold("  Active Project"))
        print(dim("  " + "─" * 50))
        row("Name",     proj.name)
        if proj.file:
            row("File",     proj.file)
        if proj.language:
            row("Language", proj.language)
        if proj.path:
            row("Path",     proj.path)
        row("Confidence", f"{proj.confidence:.0%}")

    if summary.recent_actions:
        print()
        print(bold("  Recent Actions"))
        print(dim("  " + "─" * 50))
        for a in summary.recent_actions:
            col = green if a.status == "success" else (yellow if a.status == "partial" else red)
            print(f"    {col(f'[{a.status[:1].upper()}]')}  {a.command[:54]}")

    if summary.suggestions:
        print()
        print(bold("  Suggested Next Steps"))
        print(dim("  " + "─" * 50))
        for i, h in enumerate(summary.suggestions, 1):
            print(f"    {dim(str(i)+'.'+''):5} {h}")

    if summary.memory_snapshot:
        print()
        print(bold("  Memory Context"))
        print(dim("  " + "─" * 50))
        for k, v in summary.memory_snapshot.items():
            print(f"    {cyan(k):<28} {v}")

    print()


def _print_context_project(engine: "OrbitContextEngine") -> None:
    """
    Pretty-print the active project detected by OrbitContextEngine.

    Calls detect_active_project() and renders a ProjectSnapshot in the
    standard ORBIT box style.  Gracefully handles the case where no
    project is detected.
    """
    try:
        proj = engine.detect_active_project()
    except Exception as exc:
        print(red(f"\n  [CONTEXT ENGINE] Project detection failed: {exc}\n"))
        return

    print()
    print(bold(cyan("  ┌─ NEMO Context Engine — Active Project ─────────────────")))

    if proj is None:
        print(bold(f"  │  {yellow('No active project detected.')}"))
        print(dim("  │"))
        print(dim("  │  Tip: Open a project in VS Code, PyCharm, or another"))
        print(dim("  │  editor, or browse to a GitHub repository."))
    else:
        def row(label: str, value: object) -> None:
            val = str(value) if value is not None else dim("(none)")
            print(f"  │  {cyan(label + ':'):<26} {val}")

        row("Project", proj.name)
        if proj.file:
            row("File",     proj.file)
        if proj.language:
            row("Language", proj.language)
        if proj.path:
            row("Path",     proj.path[:60])
        row("Confidence", f"{proj.confidence:.0%}")

    print(dim("  └────────────────────────────────────────────────────────────"))
    print()



_DEMO_COMMANDS = [
    "open chatgpt",
    "search latest AI news on google",
    "open notepad and calculator",
    "create folder orbit_test",
]

# ══════════════════════════════════════════════════════════════════════════════
# SYSTEM_COMMANDS  — voice commands that bypass NLP / planner entirely
# ══════════════════════════════════════════════════════════════════════════════
#
# Format: { command_prefix : description }
# These are matched BEFORE any NLP or planner pass.
# Adding a new voice command here documents it for 'help' and for static analysis.
#
SYSTEM_COMMANDS: Dict[str, str] = {
    "speak":          "Speak <text> aloud via TTS  (Usage: speak <text>)",
    "voices":         "List all installed Windows SAPI voices",
    "set voice":      "Switch TTS voice by partial name  (Usage: set voice <name>)",
    "voice on":       "Start voice engine (wake-word: 'hey orbit')",
    "voice off":      "Stop voice engine",
    "voice status":   "Show voice engine state + active voice",
    "voice mode":     "Switch TTS backend: offline | neural  (Usage: voice mode offline)",
    "listen":         "One-shot listen without wake-word",
    "stop listening": "Stop active one-shot listen / interrupt TTS",
}


_HELP_TEXT = """
  NEMO Commands
  --------------------------------------------------
  <any English command>   Parse and execute directly

  help                    Show this help
  history                 Show this session's history
  context                 Show current session context
  context clear           Wipe session context
  tools                   List all registered NEMO tools
  tool <name>             Inspect a specific tool
  search tools <query>    Search tools by keyword
  plan <goal>             Debug planner: show tools + reasoning (no execution)
  tplan <goal>            TaskPlanner dry-run: full analysis + generated steps
  execute <goal>          Autonomous multi-step goal execution (TaskPlanner)
  plans                   Show TaskPlanner history from data/plans.json
  debug                   Toggle debug/verbose mode
  demo                    Run built-in demo commands
  quit / exit / q         Shutdown NEMO

  Long-Term Memory
  --------------------------------------------------
  memories                Show all stored long-term memories
  remember <text>         Teach NEMO something (NLP extracted)
  forget <key>            Delete a stored memory by key

  Routines & Proactive Intelligence
  --------------------------------------------------
  routines                List saved routines + behavioral analytics
  create routine <name>   Start recording commands into a named routine
  stop recording          Save the recorded commands as a routine
  run <name>              Execute a saved routine
  delete routine <name>   Remove a saved routine
  suggest                 Show proactive suggestions based on your habits

  Routine examples
  --------------------------------------------------
  create routine morning
  open gmail
  open github
  open vscode
  stop recording
  run morning routine
  routines
  delete routine morning

  Situational Awareness
  --------------------------------------------------
  what am i doing         High-level summary of current activity
  what am i working on    Detect the active project and file
  awareness               Full situational context panel
  continue my work        Resume last task (enriched planner context)
  recent actions          Show last 5 executed commands
  next steps              Suggest what to do next
  context_test            Run Context Engine diagnostic checks [PASS/FAIL]

  App Discovery
  --------------------------------------------------
  list apps               Show all discovered applications
  list apps exe           Show only EXE apps
  list apps uwp           Show only UWP/Store apps
  refresh apps            Force rescan and update registry
  find app <name>         Fuzzy-search for an app by name

  TaskPlanner Autonomous Execution
  --------------------------------------------------
  tplan setup coding workspace
  tplan research latest AI news
  execute setup coding workspace
  execute research latest AI news
  plans

  Voice Interface
  --------------------------------------------------
  speak <text>            Speak text directly via TTS (bypasses NLP pipeline)
  voice on                Start voice engine (wake-word: 'hey orbit')
  voice off               Stop voice engine
  voice status            Show voice engine state + active voice
  voice mode offline      Switch TTS to pyttsx3 (offline, default)
  voice mode neural       Switch TTS to edge-tts (neural, needs internet)
  voices                  List all installed Windows SAPI voices
  set voice <name>        Switch voice by partial name (e.g. 'set voice zira')
  listen                  One-shot listen without wake-word
  stop listening          Stop active one-shot listen

  NEMO Brain — Intent + Decision + Planning + Execution
  --------------------------------------------------
  intent_debug <text>     Classify intent and print full breakdown
  intent_history          Show rolling last-25 classified intents
  decision_debug <text>   Full Brain breakdown: intent + engine + provider + planner
  plan_debug <goal>       Generate + display an execution plan (no execution)
  execution_debug         Show current execution session + last 10 session history
  provider_debug          Show provider health, scores, and selection reason
  provider_benchmark      Benchmark all available providers (sends test prompt)

  Agent Controller
  --------------------------------------------------
  agent_status            Current state, provider, planner, request count, avg latency
  agent_metrics           Provider usage, planner/memory/vision usage, failure stats

  Agent Mode (v1 — Goal-Oriented Autonomous Execution)
  --------------------------------------------------
  agent_mode on           Enable Agent Mode (multi-step goal execution)
  agent_mode off          Disable Agent Mode (single-shot requests only)
  agent_goal              Show active goal progress and goal ID
  agent_stop [id]         Cancel active goal (optionally by goal ID)
  agent_resume [id]       Resume a paused goal (optionally by goal ID)
  agent_history           Show completed goal history (from MemoryEngine)
  agent_clear             Clear the in-process goal history index

  Skill System (Phase 7)
  --------------------------------------------------
  skills                  List all loaded skills (name, version, health, intents)
  skill_info <name>       Show full detail for a skill (description, stats, actions)
  reload_skills           Hot-reload all skills without restarting NEMO

  Cognitive Strategy Engine (Phase 9)
  --------------------------------------------------
  strategy_status         Show CSE configuration, status, and summary metrics
  strategy_explain <text> Explain how NEMO would approach a specific request
  strategy_metrics        Show full Cognitive Strategy Engine runtime metrics

  Knowledge Engine (Phase 10A)
  --------------------------------------------------
  knowledge_status        Show Knowledge Engine configuration and status
  knowledge_graph         Show Knowledge Graph statistics and version
  knowledge_metrics       Show full Knowledge Engine runtime metrics
  knowledge_explain <text>  Show KnowledgePlanner decomposition for a query
  knowledge_package <text>  Run full pipeline (memory+context) and show package

  Knowledge Acquisition Layer (Phase 10B)
  --------------------------------------------------
  knowledge_sources            List all registered adapters and their capabilities
  knowledge_scan               Run LocalDocumentAdapter + LocalFileAdapter on configured paths
  knowledge_search <query>     Run full acquisition pipeline and show evidence
  knowledge_adapter_status     Show per-adapter health, latency, and failure counts
  knowledge_acquisition_metrics  Show full AcquisitionMetrics table

  Document Intelligence Engine (Phase 11)
  --------------------------------------------------
  document_parse <path>        Parse a document and show full structured summary
  document_summary <path>      Show title, author, sections, tables, images (brief)
  document_structure <path>    Show full section hierarchy with levels
  document_chunks <path>       Show all chunks with metadata and token counts
  document_metrics             Show DocumentIntelligenceEngine runtime metrics

  Reflection Engine (Phase 12)
  --------------------------------------------------
  reflection_status            Show Reflection Engine configuration and status
  reflection_metrics           Show reflection counters and quality distribution
  reflection_explain "<text>"  Reflect on a response text and show full report
  reflection_validate "<text>" Quick pass/fail validation of a response text

  User Intelligence & Personalization (Phase 13)
  --------------------------------------------------
  user_status              Show User Intelligence System status and counters
  user_profile             Show learned user profile (habits, preferences, apps)
  user_habits              Show all detected behavioural habits with confidence
  user_preferences         Show all learned preferences with confidence
  user_workflows           Show detected command-sequence workflows
  user_predictions         Show predicted next actions (advisory only)
  user_recommendations     Show current non-intrusive recommendations
  user_metrics             Show full User Intelligence runtime metrics
  user_model_signals       Show task-scoped model preference signals (advisory)
  user_reset               Wipe all learned user data (privacy control)
  user_export              Export all learned data to JSON
  user_import <json>       Import previously exported learning data

  LLM Provider
  --------------------------------------------------
  llm_status              Show active provider, model, and availability
  llm_ask <prompt>        Send prompt directly to LLM — bypass all pipelines
  llm_ping                Send 'Reply only with PONG' — verify provider works
  llm_debug <prompt>      Full diagnostic: raw response, type, candidates, text
  set llm gemini          Switch to Google Gemini (free, needs GEMINI_API_KEY)
  set llm ollama          Switch to local Ollama (free, needs ollama serve)
  set llm openai          Switch to OpenAI (needs OPENAI_API_KEY)
  set llm claude          Switch to Anthropic Claude (needs ANTHROPIC_API_KEY)
  set llm nvidia          Switch to NVIDIA NIM (needs NVIDIA_API_KEY)

  Vision Interface (Vision V1.1)
  --------------------------------------------------
  screenshot              Capture the current screen and save as PNG
  what is on screen       Summarize screen content (contextual — window title + OCR)
  read screen             OCR the screen and list all detected text
  read this error         OCR the screen (alias for read screen)
  list windows            Enumerate all visible desktop windows
  list open windows       Same as 'list windows'
  find text <query>       Locate text on screen (active-window-first OCR)
  click text <label>      Click text on screen (DANGEROUS — terminal-safe)
  vision debug            Capture annotated OCR screenshot (all regions labelled)
  vision debug <query>    Same, with query matches highlighted in blue

  Vision examples
  --------------------------------------------------
  screenshot
  what is on screen
  list open windows
  find text github
  click text Search
  read this error
  vision debug
  vision debug search bar

  Example commands
  --------------------------------------------------
  speak hello from orbit
  speak the weather is great today
  voices
  set voice zira
  open github
  find AI news
  open youtube and search lo-fi music
  open my coding folder
  open browser
  shutdown
"""


def _print_llm_status(llm: "LLMEngine") -> None:
    """Pretty-print the LLM provider status panel."""
    try:
        st = llm.get_status()
    except Exception as exc:
        print(red(f"\n  [LLM] Could not retrieve status: {exc}\n"))
        return

    print()
    print(bold(cyan("  ┌─ NEMO LLM Status ───────────────────────────────────────┐")))

    # Active provider
    pname  = st.get("active_provider", "none")
    pmodel = st.get("active_model",    "n/a")
    avail  = st.get("is_available",    False)
    reason = st.get("unavailable_reason", "")
    icon   = green("✔") if avail else yellow("⚠")
    print(f"  │  Active provider : {bold(pname)}")
    print(f"  │  Model           : {pmodel}")
    print(f"  │  Status          : {icon}  {'ready' if avail else 'unavailable'}")
    if reason:
        print(yellow(f"  │  Why unavailable : {reason}"))

    # Config
    cfg = st.get("config", {})
    print(dim("  │"))
    print(dim(f"  │  config.json     : default_llm={cfg.get('default_llm','?')}"))

    # All providers
    print(dim("  │"))
    print(dim("  │  Provider availability:"))
    for p in st.get("all_providers", []):
        p_icon   = green("✔") if p["available"] else red("✘")
        p_detail = p["reason"] if not p["available"] else f"model={p['model']}"
        print(f"  │    {p_icon} {p['name']:<10} {dim(p_detail)}")

    print(bold(cyan("  └──────────────────────────────────────────────────────────┘")))
    if not avail:
        print(yellow("  ℹ  LLM features disabled — rule-based pipeline active."))
        print(dim("     Set a provider key in nemo/.env and restart NEMO."))
    print()


def _print_nvidia_status(llm: "LLMEngine") -> None:
    """Pretty-print NVIDIA NIM provider diagnostic status panel."""
    from core.providers.nvidia import NVIDIANIMProvider
    try:
        # Find the nvidia provider — either active or freshly instantiated
        prov = None
        if (llm._provider is not None
                and getattr(llm._provider, "provider_name", "") == "nvidia"):
            prov = llm._provider
        else:
            prov = NVIDIANIMProvider()
        status = prov.get_status()
    except Exception as exc:
        print(red(f"\n  [NVIDIA] Could not retrieve status: {exc}\n"))
        return

    avail = status.get("is_available", False)
    state = status.get("health_state", "UNKNOWN")
    model = status.get("model", "n/a")
    icon  = green("✔") if avail else yellow("⚠")

    print()
    print(bold(cyan("  ┌─ NVIDIA NIM Status ─────────────────────────────────────┐")))
    print(f"  │  Health state     : {bold(state)}")
    print(f"  │  Status           : {icon}  {'ready' if avail else 'unavailable'}")
    print(f"  │  Active model     : {model}")
    print(f"  │  Base URL         : {status.get('base_url', 'n/a')}")
    # NEVER print the key value — boolean only
    key_ok = status.get("api_key_configured", False)
    key_icon = green("✔  configured") if key_ok else red("✘  not set")
    print(f"  │  NVIDIA_API_KEY   : {key_icon}")
    if not key_ok:
        print(yellow("  │  → Get a free key at https://build.nvidia.com"))
    print(dim("  │"))
    reason = status.get("unavailable_reason", "")
    if reason:
        print(yellow(f"  │  Reason           : {reason}"))
    print(dim(f"  │  Timeout          : {status.get('timeout_s', 30)}s"))
    print(dim(f"  │  Max retries      : {status.get('max_retries', 2)}"))
    print(dim(f"  │  Cache age        : {status.get('health_cache_age_s', 0.0)}s"))
    m = status.get("metrics", {})
    print(dim("  │"))
    print(dim(f"  │  Requests         : {m.get('total_requests', 0)}  "
              f"ok={m.get('successful', 0)}  fail={m.get('failed', 0)}  "
              f"retries={m.get('retries', 0)}"))
    avg = m.get("avg_latency_s", 0.0)
    print(dim(f"  │  Avg latency      : {avg:.3f}s"))
    print(bold(cyan("  └──────────────────────────────────────────────────────────┘")))
    if not avail and not key_ok:
        print(dim("  To activate: set NVIDIA_API_KEY=nvapi-... in orbit/.env, then restart."))
    print()


def _print_nvidia_models() -> None:
    """List all registered NVIDIA NIM models from the ModelRegistry."""
    try:
        from core.models import MODEL_REGISTRY
        from core.models.builtin_models import register_builtin_models
        # Populate registry if empty
        if len(MODEL_REGISTRY) == 0:
            register_builtin_models(MODEL_REGISTRY)
        models = MODEL_REGISTRY.list_by_provider("nvidia")
    except Exception as exc:
        print(red(f"\n  [NVIDIA] Could not load model registry: {exc}\n"))
        return

    print()
    print(bold(cyan("  ┌─ NVIDIA NIM Models ─────────────────────────────────────┐")))
    if not models:
        print(dim("  │  No NVIDIA models registered."))
    else:
        print(dim(f"  │  {len(models)} registered models:"))
        print(dim("  │"))
        for m in models:
            enabled_icon = green("✔") if m.enabled else dim("○")
            caps = ", ".join(sorted(c.name for c in m.capabilities))
            ctx  = f"{m.context_window//1000}K" if m.context_window else "?"
            print(f"  │  {enabled_icon}  [{m.priority}] {bold(m.model_id)}")
            print(dim(f"  │       {m.display_name}"))
            print(dim(f"  │       ctx={ctx}  tools={'yes' if m.supports_tools else 'no'}  "
                      f"stream={'yes' if m.supports_streaming else 'no'}"))
            print(dim(f"  │       caps: {caps}"))
            print(dim("  │"))
    print(bold(cyan("  └──────────────────────────────────────────────────────────┘")))
    print(dim("  Use: nvidia_model <model_id>   to switch the active model."))
    print()


def _set_nvidia_model(llm: "LLMEngine", model_id: str) -> None:
    """Switch the active NVIDIA NIM model (runtime only, not persisted)."""
    from core.providers.nvidia import NVIDIANIMProvider
    prov = getattr(llm, "_provider", None)
    if not isinstance(prov, NVIDIANIMProvider):
        print(yellow(f"\n  [NVIDIA] Active provider is not NVIDIA. Run: set llm nvidia first.\n"))
        return
    try:
        prov.set_model(model_id)
        print(green(f"\n  [NVIDIA] ✔  Active model switched to: {model_id}\n"))
    except Exception as exc:
        print(red(f"\n  [NVIDIA] Failed to switch model: {exc}\n"))


def _print_model_registry() -> None:
    """List all models registered in the ModelRegistry across all providers."""
    try:
        from core.models import MODEL_REGISTRY
        from core.models.builtin_models import register_builtin_models
        if len(MODEL_REGISTRY) == 0:
            register_builtin_models(MODEL_REGISTRY)
        models = MODEL_REGISTRY.list_models()
    except Exception as exc:
        print(red(f"\n  [Models] Could not load model registry: {exc}\n"))
        return

    print()
    print(bold(cyan("  ┌─ NEMO Model Registry ───────────────────────────────────┐")))
    if not models:
        print(dim("  │  No models registered."))
    else:
        current_provider = None
        for m in models:
            if m.provider != current_provider:
                current_provider = m.provider
                print(dim(f"  │"))
                print(f"  │  {bold(current_provider.upper())}")
            enabled_icon = green("✔") if m.enabled else dim("○")
            exp_flag     = dim("  [experimental]") if m.experimental else ""
            ctx = f"{m.context_window//1000}K" if m.context_window else "?"
            print(f"  │    {enabled_icon} {m.model_id:<48} ctx={ctx}{exp_flag}")
    print(dim("  │"))
    print(dim(f"  │  Total: {len(models)} models"))
    print(bold(cyan("  └──────────────────────────────────────────────────────────┘")))
    print(dim("  Use: model_info <provider> <model_id>   for full details."))
    print()


def _print_model_info(provider: str, model_id: str) -> None:
    """Print full descriptor detail for a single model."""
    try:
        from core.models import MODEL_REGISTRY
        from core.models.builtin_models import register_builtin_models
        if len(MODEL_REGISTRY) == 0:
            register_builtin_models(MODEL_REGISTRY)
        desc = MODEL_REGISTRY.get(provider, model_id)
    except Exception as exc:
        print(red(f"\n  [Models] Registry error: {exc}\n"))
        return

    if desc is None:
        print(yellow(f"\n  [Models] Not found: provider={provider!r} model_id={model_id!r}"))
        print(dim("  Run 'models' to list all registered models.\n"))
        return

    d = desc.to_dict()
    print()
    print(bold(cyan("  ┌─ Model Info ────────────────────────────────────────────┐")))
    print(f"  │  Model ID         : {bold(d['model_id'])}")
    print(f"  │  Display name     : {d['display_name']}")
    print(f"  │  Provider         : {d['provider']}")
    print(f"  │  Enabled          : {green('yes') if d['enabled'] else red('no')}")
    print(f"  │  Experimental     : {'yes' if d['experimental'] else 'no'}")
    print(f"  │  Priority         : {d['priority']}")
    ctx = f"{d['context_window']//1000}K tokens" if d['context_window'] else "unknown"
    print(f"  │  Context window   : {ctx}")
    print(f"  │  Streaming        : {'yes' if d['supports_streaming'] else 'no'}")
    print(f"  │  Tool calling     : {'yes' if d['supports_tools'] else 'no'}")
    print(f"  │  Structured out   : {'yes' if d['supports_structured_output'] else 'no'}")
    print(dim(f"  │  Modalities in   : {', '.join(d['modalities_in'])}"))
    print(dim(f"  │  Modalities out  : {', '.join(d['modalities_out'])}"))
    print(dim("  │"))
    print(dim(f"  │  Capabilities    : {', '.join(d['capabilities'])}"))
    if d.get("metadata"):
        print(dim("  │"))
        print(dim("  │  Metadata:"))
        for k, v in d["metadata"].items():
            print(dim(f"  │    {k}: {v}"))
    print(bold(cyan("  └──────────────────────────────────────────────────────────┘")))
    print()


# ── Phase 8B: Model Routing CLI helpers ──────────────────────────────────────

def _print_model_routing_status(llm: "LLMEngine") -> None:
    """Print current model routing mode and statistics."""
    mode = llm.get_routing_mode() if hasattr(llm, "get_routing_mode") else "manual"
    stats = llm.get_routing_stats() if hasattr(llm, "get_routing_stats") else {}

    print()
    print(bold(cyan("  ┌─ Model Routing Status ─────────────────────────────────────┐")))
    mode_color = green(mode.upper()) if mode == "manual" else bold(green(mode.upper()))
    print(f"  │  Routing mode         : {mode_color}")
    print(f"  │  Default              : MANUAL (safe — existing behavior)")
    print(dim("  │"))
    if stats:
        print(f"  │  Total requests       : {stats.get('total_routing_requests', 0)}")
        print(f"  │  Successes            : {stats.get('routing_successes', 0)}")
        print(f"  │  Failures             : {stats.get('routing_failures', 0)}")
        print(f"  │  Fallbacks triggered  : {stats.get('fallback_count', 0)}")
        print(f"  │  Fallbacks succeeded  : {stats.get('fallback_success_count', 0)}")
        ewma_ms = round(stats.get('routing_latency_ewma', 0.0) * 1000, 2)
        print(f"  │  Routing latency EWMA : {ewma_ms} ms")
    else:
        print(dim("  │  No routing requests yet (router not yet initialized)"))
    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()
    print(dim("  Commands:"))
    print(dim("    model_routing manual        — switch to MANUAL mode (default)"))
    print(dim("    model_routing auto          — switch to AUTO mode"))
    print(dim("    route_model <profile>       — show which model would be selected"))
    print(dim("    route_model <profile> --explain — detailed routing explanation"))
    print(dim("    model_performance           — show per-model reliability scores"))
    print()


def _route_model_command(llm: "LLMEngine", profile_name: str, explain: bool = False) -> None:
    """Show which model the router would select for a given profile."""
    try:
        from core.model_routing.profiles import RoutingProfile, build_request_for_profile
        from core.model_routing.defaults import get_model_router
        from core.models.builtin_models import register_builtin_models
        from core.models import MODEL_REGISTRY

        # Normalize profile name
        try:
            profile = RoutingProfile(profile_name.lower().strip())
        except ValueError:
            valid = [p.value for p in RoutingProfile]
            print(yellow(f"\n  Unknown profile: {profile_name!r}"))
            print(yellow(f"  Valid profiles: {', '.join(valid)}\n"))
            return

        # Ensure models registered
        register_builtin_models(MODEL_REGISTRY)

        # Build provider instances (probe all known providers without API calls)
        provider_instances = {}
        try:
            from core.providers import PROVIDER_REGISTRY
            for pname, pcls in PROVIDER_REGISTRY.items():
                if llm._provider and llm._provider.provider_name == pname:
                    provider_instances[pname] = llm._provider
                else:
                    try:
                        kwargs = {}
                        if pname == "gemini":
                            kwargs["model"] = llm._config.get("gemini_model", "gemini-2.0-flash")
                        elif pname == "ollama":
                            kwargs["model"] = llm._config.get("ollama_model", "llama3.2")
                            kwargs["host"]  = llm._config.get("ollama_host", "http://localhost:11434")
                        provider_instances[pname] = pcls(**kwargs)
                    except Exception:
                        pass
        except Exception:
            pass

        router = get_model_router(
            registry           = MODEL_REGISTRY,
            provider_instances = provider_instances,
            force_new          = False,
        )
        router.update_provider_instances(provider_instances)

        request = build_request_for_profile(profile)

        if explain:
            explanation = router.explain_routing(request)
            print()
            for line in explanation.splitlines():
                print(f"  {line}")
            print()
        else:
            result = router.route(request)
            print()
            print(bold(cyan("  ┌─ Model Routing Decision ───────────────────────────────────┐")))
            print(f"  │  Profile     : {profile.value}")
            if result.success:
                print(f"  │  Selected    : {bold(result.provider)}/{bold(result.model_id)}")
                print(f"  │  Score       : {result.score:.3f}")
                print(f"  │  Reason      : {result.reason}")
                if result.fallback_candidates:
                    fb = result.fallback_candidates[0]
                    print(dim(f"  │  1st Fallback: {fb.provider}/{fb.model_id} (score={fb.score:.3f})"))
            else:
                print(f"  │  Result      : {red('No eligible model')}")
                print(f"  │  Reason      : {result.reason}")
            lat_ms = round(result.routing_latency_s * 1000, 2)
            print(dim(f"  │  Latency     : {lat_ms} ms"))
            print(dim(f"  │  Rejected    : {len(result.rejected_candidates)} models"))
            print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
            print()

    except Exception as exc:
        print(red(f"\n  [route_model] Error: {exc}\n"))


def _print_model_performance(
    llm: "LLMEngine",
    provider: "Optional[str]" = None,
    model_id: "Optional[str]" = None,
) -> None:
    """Print EWMA reliability scores for all models (or a specific one)."""
    try:
        router = getattr(llm, "_model_router", None)
        if router is None:
            print(yellow("\n  Model router not yet initialized. Use 'route_model <profile>' first.\n"))
            return

        perf_store = router._perf_store
        if provider is not None and model_id is not None:
            rec = perf_store.get_record(provider, model_id)
            if rec is None:
                print(yellow(f"\n  No performance data for {provider}/{model_id} yet.\n"))
                return
            records = [rec]
        else:
            records = perf_store.list_records()

        if not records:
            print(yellow("\n  No performance data yet. Performance is recorded after routed requests.\n"))
            return

        print()
        print(bold(cyan("  ┌─ Model Performance (EWMA Reliability) ────────────────────────┐")))
        for rec in records:
            score_pct = round(rec["ewma_score"] * 100, 1)
            score_str = (
                green(f"{score_pct}%") if score_pct >= 80
                else yellow(f"{score_pct}%") if score_pct >= 50
                else red(f"{score_pct}%")
            )
            print(
                f"  │  {rec['provider']}/{rec['model_id']:<45} "
                f"EWMA={score_str}  "
                f"reqs={rec['total_requests']}  "
                f"lat={rec['avg_latency_s']}s"
            )
        print(bold(cyan("  └───────────────────────────────────────────────────────────────────┘")))
        print()

    except Exception as exc:
        print(red(f"\n  [model_performance] Error: {exc}\n"))


def _llm_ask(llm: "LLMEngine", prompt: str) -> None:
    """
    Diagnostic: send *prompt* directly to LLMEngine.ask().
    Bypasses planner, vision, and workflow parser entirely.
    """
    print()
    if not llm.is_available():

        st = llm.get_status()
        reason = st.get("unavailable_reason", "No provider configured.")
        print(yellow("  [LLM] ⚠  Provider unavailable — cannot send prompt."))
        print(yellow(f"     → {reason}"))
        print(dim("     Run 'llm_status' for details.\n"))
        return

    provider = llm._provider.provider_name if llm._provider else "?"
    model    = llm.model
    print(dim(f"  [LLM] Sending to {provider} ({model})…"))
    print()

    try:
        response = llm.ask(prompt)
        if response is None:
            # None means provider unavailable — shouldn't happen at this point
            print(yellow("  [LLM] No response returned (provider became unavailable).\n"))
        elif isinstance(response, str) and response.startswith("[LLM ERROR]"):
            # Surface provider errors clearly
            error_body = response[len("[LLM ERROR]"):].strip()
            print(red("  ┌─ LLM Error ───────────────────────────────────────────────┐"))
            for line in error_body.splitlines():
                print(red(f"  │  {line}"))
            print(red("  └───────────────────────────────────────────────────────────┘"))
            # Check for common actionable errors
            if "429" in error_body or "RESOURCE_EXHAUSTED" in error_body:
                print(yellow("  ⚠  Rate limit / quota exhausted."))
                print(dim("     Free tier quota may be used up for today."))
                print(dim("     Try: set llm ollama  (local, no quota)"))
                print(dim("     Or wait a few minutes and try again."))
            elif "401" in error_body or "API_KEY" in error_body.upper():
                print(yellow("  \u26a0  API key rejected."))
                print(dim("     Check GEMINI_API_KEY in orbit/.env"))
            print()
        else:
            # Success — print raw response
            print(bold(cyan("  ┌─ LLM Response ────────────────────────────────────────────┐")))
            for line in response.splitlines():
                print(f"  │  {line}")
            print(bold(cyan("  └───────────────────────────────────────────────────────────┘")))
            print()
    except Exception as exc:
        print(red(f"  [LLM] ask() raised an unexpected error: {exc}\n"))


def _llm_ping(llm: "LLMEngine") -> None:
    """
    Diagnostic: send a fixed ping prompt and verify the provider replies.
    Useful to confirm Gemini (or any provider) is wired correctly end-to-end.
    """
    _PING_PROMPT = "Reply only with the word PONG"
    print()
    if not llm.is_available():
        st = llm.get_status()
        reason = st.get("unavailable_reason", "No provider configured.")
        print(yellow("  [LLM] ⚠  Provider unavailable — ping failed."))
        print(yellow(f"     → {reason}"))
        print(dim("     Run 'llm_status' for details.\n"))
        return

    provider = llm._provider.provider_name if llm._provider else "?"
    model    = llm.model
    print(dim(f"  [LLM] Pinging {provider} ({model})…"))

    try:
        response = llm.ask(_PING_PROMPT)
        if response is None:
            print(red("  [LLM] PING ✘  — provider returned None.\n"))
        elif isinstance(response, str) and response.startswith("[LLM ERROR]"):
            error_body = response[len("[LLM ERROR]"):].strip()
            print(red(f"  [LLM] PING ✘  — provider error:"))
            for line in error_body.splitlines()[:5]:  # first 5 lines only
                print(red(f"     {line}"))
            if "429" in error_body or "RESOURCE_EXHAUSTED" in error_body:
                print(yellow("  ⚠  Rate limit / quota exhausted — provider is wired correctly but quota is used up."))
                print(dim("     Try: set llm ollama"))
            print()
        else:
            clean = response.strip().upper()
            if "PONG" in clean:
                print(green(f"  [LLM] PING ✔  — got: {response.strip()!r}\n"))
            else:
                print(yellow(f"  [LLM] PING ~  — unexpected reply: {response.strip()!r}"))
                print(dim("     (Provider is reachable but didn't follow instructions)\n"))
    except Exception as exc:
        print(red(f"  [LLM] PING ✘  — error: {exc}\n"))


def _llm_debug(llm: "LLMEngine", prompt: str) -> None:
    """
    Full diagnostic: print every detail of a Gemini API call.
    Uses GeminiProvider.debug_info() + a live call with full introspection.
    """
    print()
    print(bold(cyan("  ┌─ LLM Debug Report ────────────────────────────────────────┐")))

    # 1 — Provider identity
    provider = llm._provider
    if provider is None:
        print(red("  │  No provider configured."))
        print(bold(cyan("  └───────────────────────────────────────────────────────────┘")))
        print()
        return

    print(f"  │  Provider      : {provider.provider_name}")
    print(f"  │  Model         : {provider.model_name}")
    print(f"  │  SDK active    : {getattr(provider, '_sdk', 'n/a')}")
    print(f"  │  is_available  : {provider.is_available()}")
    print(f"  │  reason        : {provider.unavailable_reason or '(none)'}")

    # 2 — Debug info (GeminiProvider-specific)
    if hasattr(provider, "debug_info"):
        try:
            info = provider.debug_info()
            print(dim("  │"))
            print(dim(f"  │  api_key_set         : {info.get('api_key_set')}"))
            print(dim(f"  │  new_sdk_available   : {info.get('new_sdk_available')}"))
            print(dim(f"  │  legacy_sdk_available: {info.get('legacy_sdk_available')}"))
            print(dim(f"  │  new_client          : {info.get('new_client', 'n/a')}"))
        except Exception as e:
            print(dim(f"  │  debug_info() error: {e}"))

    print(dim("  │"))
    print(f"  │  Prompt ({len(prompt)} chars): {prompt[:80]!r}")

    if not provider.is_available():
        print(bold(cyan("  └───────────────────────────────────────────────────────────┘")))
        print(yellow("  ⚠  Provider not available — no API call made.\n"))
        return

    # 3 — Live API call with full introspection
    print(dim("  │"))
    print(dim("  │  Making API call…"))

    raw_response  = None
    raw_exc       = None
    response_text = None

    try:
        # Bypass LLMEngine to call the provider directly for maximum detail
        raw_response = provider._new_client.models.generate_content(  # type: ignore[union-attr]
            model    = provider.model_name,
            contents = prompt,
        ) if getattr(provider, "_new_client", None) else (
            provider._legacy_model_obj.generate_content(prompt)  # type: ignore[union-attr]
            if getattr(provider, "_legacy_model_obj", None) else None
        )
    except Exception as exc:
        raw_exc = exc

    print(dim("  │"))
    if raw_exc is not None:
        print(red(f"  │  Exception type: {type(raw_exc).__name__}"))
        for line in str(raw_exc).splitlines()[:8]:
            print(red(f"  │  {line}"))
        if "429" in str(raw_exc) or "RESOURCE_EXHAUSTED" in str(raw_exc):
            print(yellow("  │  ► 429 Rate limit / quota exhausted"))
    elif raw_response is not None:
        print(dim(f"  │  Response type     : {type(raw_response).__name__}"))
        print(dim(f"  │  Response repr     : {repr(raw_response)[:200]}"))
        # Try to extract text
        text_attr = getattr(raw_response, "text", _SENTINEL := object())
        if text_attr is not _SENTINEL:
            print(dim(f"  │  response.text     : {repr(text_attr)[:200]}"))
            response_text = str(text_attr).strip() if text_attr else None
        candidates = getattr(raw_response, "candidates", None)
        print(dim(f"  │  candidates count  : {len(candidates) if candidates else 0}"))
        if candidates:
            c0 = candidates[0]
            parts = getattr(getattr(c0, "content", None), "parts", [])
            print(dim(f"  │  parts count       : {len(parts)}"))
            if parts:
                p0_text = getattr(parts[0], "text", None)
                print(dim(f"  │  parts[0].text     : {repr(p0_text)[:200]}"))
                if response_text is None and p0_text:
                    response_text = str(p0_text).strip()
    else:
        print(yellow("  │  No response and no exception — raw_response is None"))

    print(dim("  │"))
    print(f"  │  Final extracted text: {repr(response_text)[:200]}")
    print(bold(cyan("  └───────────────────────────────────────────────────────────┘")))
    if response_text:
        print(green(f"  ✔  Gemini is working. Response: {response_text!r}\n"))
    elif raw_exc is not None:
        print(yellow(f"  ⚠  API call failed — see error above.\n"))
    else:
        print(red("  ✘  No text extracted from response — check candidates structure above.\n"))


# ══════════════════════════════════════════════════════════════════════════════
# Intent Router helpers
# ══════════════════════════════════════════════════════════════════════════════

def _print_intent_debug(router: "IntentRouter", text: str) -> None:
    """
    Diagnostic: classify *text* and print a full intent breakdown.
    Bypasses all pipelines — calls IntentRouter.classify() directly.
    """
    print()
    result = router.classify(text)

    conf_color = green if result.confidence >= 0.85 else (
        yellow if result.confidence >= 0.60 else red
    )

    print(bold(cyan("  ┌─ Intent Classification ──────────────────────────────────────┐")))
    print(f"  │  Input      : {text!r}")
    print(f"  │  Intent     : {bold(result.intent)}")
    print(f"  │  Confidence : {conf_color(f'{result.confidence:.2f}')}")
    print(f"  │  Method     : {result.method}")
    print(f"  │  Source     : {result.source}")
    print(f"  │  Entities   : {result.entities!r}")
    print(f"  │  Reason     : {result.reason}")
    print(f"  │  Time       : {result.classification_time_ms:.1f} ms")
    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()


def _print_decision_debug(
    router: "IntentRouter",
    decision_router: "DecisionRouter",
    text: str,
) -> None:
    """
    Diagnostic: classify *text* and print the full Decision Router breakdown.
    Shows Intent, Engine, Provider, Planner flag, Confidence, and Reason.
    Bypasses all pipelines — calls IntentRouter.classify() then
    DecisionRouter.decide() directly.
    """
    print()
    intent_result   = router.classify(text)
    decision_result = decision_router.decide(intent_result)

    i_conf_color = green if intent_result.confidence >= 0.85 else (
        yellow if intent_result.confidence >= 0.60 else red
    )
    d_conf_color = green if decision_result.confidence >= 0.85 else (
        yellow if decision_result.confidence >= 0.60 else red
    )
    planner_color = yellow if decision_result.planner_required else green

    print(bold(cyan("  ┌─ Decision Router Breakdown ──────────────────────────────────┐")))
    print(f"  │  Input          : {text!r}")
    print(bold(cyan("  │")))
    print(f"  │  [Intent]")
    print(f"  │    Intent       : {bold(intent_result.intent)}")
    print(f"  │    Confidence   : {i_conf_color(f'{intent_result.confidence:.2f}')}")
    print(f"  │    Method       : {intent_result.method}")
    print(f"  │    Source       : {intent_result.source}")
    print(f"  │    Entities     : {intent_result.entities!r}")
    print(f"  │    Time         : {intent_result.classification_time_ms:.1f} ms")
    print(bold(cyan("  │")))
    print(f"  │  [Decision]")
    print(f"  │    Engine       : {bold(decision_result.engine)}")
    print(f"  │    Provider     : {decision_result.provider}")
    print(f"  │    Planner      : {planner_color(str(decision_result.planner_required))}")
    print(f"  │    Confidence   : {d_conf_color(f'{decision_result.confidence:.2f}')}")
    print(f"  │    Reason       : {decision_result.reason}")
    print(f"  │    Time         : {decision_result.decision_time_ms:.1f} ms")
    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()


def _print_plan_debug(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
    goal: str,
) -> None:
    """
    Diagnostic: generate and display an ExecutionPlan for *goal*.
    Bypasses all pipelines and does NOT execute anything.
    Shows Goal, Summary, Confidence, Reasoning, Estimated Duration,
    Steps (with dependencies), and Confirmation flag.
    """
    print()

    # Classify intent and make decision first (same as run())
    intent_result   = runtime.router.classify(goal)
    decision_result = runtime.decision_router.decide(intent_result)

    plan = runtime.autonomous_planner.plan(
        goal            = goal,
        intent_result   = intent_result,
        decision_result = decision_result,
        context         = runtime.context_engine,
        memory          = runtime.memory,
        runtime_state   = {"history": list(runtime._history[-5:])},
    )

    conf_color = green if plan.confidence >= 0.85 else (
        yellow if plan.confidence >= 0.60 else red
    )
    mode       = plan.metadata.get("mode", "?")
    sources    = ", ".join(plan.metadata.get("sources_used", []))

    print(bold(cyan("  ┌─ Autonomous Planner ───────────────────────────────────────────┐")))
    print(f"  │  Goal             : {goal!r}")
    print(f"  │  Summary          : {plan.summary}")
    print(f"  │  Mode             : {bold(mode)}")
    print(f"  │  Confidence       : {conf_color(f'{plan.confidence:.2f}')}")
    print(f"  │  Estimated Steps  : {plan.estimated_steps}")
    print(f"  │  Est. Duration    : {plan.estimated_duration:.1f}s")
    confirm_str = red("YES ⚠") if plan.requires_confirmation else green("No")
    print(f"  │  Confirmation     : {confirm_str}")
    print(f"  │  Sources Used     : {dim(sources)}")
    print(f"  │  Planning Time    : {plan.metadata.get('planning_time_ms', 0):.1f} ms")
    print(bold(cyan("  │")))
    print(f"  │  Reasoning:")
    for line in plan.reasoning.splitlines():
        print(f"  │    {line}")
    print(bold(cyan("  │")))
    print(f"  │  Execution Steps ({plan.estimated_steps}):")
    for step in plan.steps:
        dep_str = f" (after {step.depends_on})" if step.depends_on else ""
        opt_str = " [optional]" if step.optional else ""
        retry_str = " [no-retry]" if not step.can_retry else ""
        print(
            f"  │    {dim(str(step.id).rjust(2))}. "
            f"[{bold(step.engine)}] {step.action} — {step.description}"
            f"{dim(dep_str)}{dim(opt_str)}{dim(retry_str)}"
            f"  {dim(f'~{step.estimated_duration:.1f}s')}"
        )
    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()


def _print_execution_debug(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """
    Diagnostic: show current Execution Monitor state and last 10 session history.
    Displays: current session goal, progress bar, step-level breakdown,
    retry counts, failed steps, and session history.
    """
    from core.execution_monitor import _progress_bar, ExecutionState
    print()
    monitor = runtime.execution_monitor

    # ── Current session ───────────────────────────────────────────────────────
    current = monitor.current_session
    print(bold(cyan("  ┌─ Execution Monitor ────────────────────────────────────────────┐")))
    if current is None:
        print(f"  │  No execution session yet. Run a command first.")
        print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
        print()
        return

    status_color = green if current.status.is_ok() else (
        yellow if current.status == ExecutionState.RUNNING else red
    )
    pct         = current.progress
    bar         = _progress_bar(pct)
    resolved    = current.success_count + current.failure_count + current.skipped_count
    total       = current.total_steps

    print(f"  │  Session ID       : {dim(current.session_id[:8])}")
    print(f"  │  Goal             : {current.goal!r}")
    print(f"  │  Status           : {status_color(current.status.value.upper())}")
    print(f"  │  Current Step     : {current.current_step or dim('(none)')}")
    print(f"  │  Progress         : {bar}  {resolved} / {total}  {pct:.0%}")
    print(f"  │  Elapsed          : {current.duration:.2f}s")
    print(f"  │  Est. Remaining   : ~{current.estimated_remaining_time:.1f}s")
    print(f"  │  Completed Steps  : {current.completed_steps or dim('none')}")
    failed_str = red(str(current.failed_steps)) if current.failed_steps else green('none')
    print(f"  │  Failed Steps     : {failed_str}")
    print(f"  │  Skipped Steps    : {current.skipped_steps or dim('none')}")
    retry_str = yellow(str(current.retry_count)) if current.retry_count else dim('0')
    print(f"  │  Retries          : {retry_str}")
    print(bold(cyan("  │")))

    if current.history:
        print(f"  │  Step History ({len(current.history)}):")
        for state in current.history:
            s_color = (
                green  if state.status == ExecutionState.SUCCESS  else
                red    if state.status == ExecutionState.FAILED   else
                yellow if state.status == ExecutionState.RETRYING else
                dim
            )
            retry_tag = f" (retry ×{state.retry_count})" if state.retry_count else ""
            err_tag   = f"  {dim(state.error[:40])}" if state.error else ""
            print(
                f"  │    {dim(str(state.step_id).rjust(2))}. "
                f"[{bold(state.engine)}] {state.action}  "
                f"{s_color(state.status.value.upper())}"
                f"{dim(retry_tag)}{err_tag}"
                f"  {dim(f'{state.duration:.2f}s')}"
            )

    print(bold(cyan("  │")))

    # ── Session history ───────────────────────────────────────────────────────
    history = monitor.session_history[-10:]
    print(f"  │  Last {len(history)} Session(s):")
    if not history:
        print(f"  │    {dim('No sessions yet.')}")
    for s in reversed(history):
        s_ok = s.status.is_ok()
        status_icon = green("✔") if s_ok else red("✘")
        retry_tag   = f" r={s.retry_count}" if s.retry_count else ""
        print(
            f"  │    {status_icon} "
            f"{s.status.value.upper():10s}  "
            f"{s.success_count}/{s.total_steps} steps  "
            f"{s.duration:.2f}s{retry_tag}  "
            f"{s.goal[:45]!r}"
        )

    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()


def _print_provider_debug(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """
    Diagnostic: display ProviderManager health, scores, and current selection.

    Shows per-provider availability, score breakdown, capabilities,
    health metrics, and the last 5 selection history entries.
    """
    print()
    pm = runtime.provider_manager
    report = pm.get_health_report()

    # ── Header ────────────────────────────────────────────────────────────────
    print(bold(cyan("  ┌─ Provider Manager ─────────────────────────────────────────────┐")))
    avail_n = report["available_count"]
    total_n = len(report["providers"])
    avail_color = green if avail_n > 0 else red
    print(f"  │  Providers      : {avail_color(str(avail_n))} / {total_n} available")
    print(f"  │  Total Requests : {report['total_requests']}")
    print(f"  │  Total Failures : {report['total_failures']}")
    print(f"  │  Total Fallbacks: {report['total_fallbacks']}")
    print(bold(cyan("  │")))

    # ── Per-provider breakdown ────────────────────────────────────────────────
    print(f"  │  Provider Scores & Health:")
    for p in report["providers"]:
        icon  = green("✔") if p["available"] else red("✘")
        name  = bold(p["name"])
        score = p["score"]
        # score bar (10 chars)
        filled = round(score * 10)
        bar = "█" * filled + "░" * (10 - filled)
        h = p["health"]
        lat_s  = f"{h['recent_lat_ms']:.0f}ms" if h["recent_lat_ms"] else "—"
        avail_s = h["availability"]
        fail_s  = f"{h['failures']}F" if h["failures"] else green("0F")
        model_s = dim(p["model"][:28]) if p["model"] != "n/a" else dim("n/a")

        print(
            f"  │    {icon} {p['name']:<8} {bar} {score:.3f}  "
            f"lat={lat_s:<6} avail={avail_s:<6} {fail_s}  {model_s}"
        )
        # Capabilities on next line
        caps = p["capabilities"]
        cap_flags = []
        if caps["reasoning"]:    cap_flags.append("reasoning")
        if caps["coding"]:       cap_flags.append("coding")
        if caps["vision"]:       cap_flags.append("vision")
        if caps["long_context"]: cap_flags.append("long_ctx")
        if caps["tool_calling"]: cap_flags.append("tools")
        offline_tag = " [offline]" if p.get("offline") else ""
        cost_tag    = f" cost={p['cost']:.1f}"
        print(f"  │           {dim(', '.join(cap_flags) + offline_tag + cost_tag)}")

    print(bold(cyan("  │")))

    # ── Current selection ─────────────────────────────────────────────────────
    for task in ("general", "coding", "planning"):
        name_sel, reason_sel = pm.select_provider(task=task)
        if name_sel:
            print(f"  │  Best for {task:<14}: {green(name_sel)}")
        else:
            print(f"  │  Best for {task:<14}: {red('none')}")

    print(bold(cyan("  │")))

    # ── Recent selection history ──────────────────────────────────────────────
    history = pm.get_selection_history()[-5:]
    if history:
        print(f"  │  Last {len(history)} Selections:")
        for r in reversed(history):
            icon = green("✔") if r.success else red("✘")
            fb   = dim(" [fallback]") if r.fallback_used else ""
            print(
                f"  │    {icon} {r.selected:<8} task={r.task:<14} "
                f"{r.latency_s * 1000:.0f}ms{fb}"
            )
    else:
        print(f"  │  No selection history yet.")

    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()


def _run_provider_benchmark(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """
    Diagnostic: run a lightweight benchmark against all available providers.

    Sends 'Reply with only the word PONG.' to each provider and reports
    response time, success, and selected model.
    """
    print()
    print(bold(cyan("  ┌─ Provider Benchmark ───────────────────────────────────────────┐")))
    print(f"  │  Prompt: {dim('Reply with only the word PONG.')}")
    print(f"  │  Running benchmark...")
    print(bold(cyan("  │")))

    pm      = runtime.provider_manager
    results = pm.benchmark(prompt="Reply with only the word PONG.", timeout_s=15.0)

    if not results:
        print(f"  │  {yellow('No providers to benchmark.')}")
    else:
        for r in results:
            icon     = green("✔") if r["success"] else red("✘")
            lat      = f"{r['latency_ms']:.0f}ms" if r["success"] else dim("—")
            preview  = dim(f"  {r['response_preview'][:50]!r}") if r["response_preview"] else ""
            err      = red(f"  {r['error'][:50]}") if r["error"] and not r["success"] else ""
            print(
                f"  │  {icon} {r['provider']:<8} {lat:<8}  "
                f"model={dim(r['model'][:30])}"
                f"{preview}{err}"
            )

    # Best performing
    winners = [r for r in results if r["success"]]
    if winners:
        best = min(winners, key=lambda r: r["latency_ms"])
        print(bold(cyan("  │")))
        print(f"  │  Fastest : {green(best['provider'])}  ({best['latency_ms']:.0f}ms)")

    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()



def _print_agent_status(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """
    Diagnostic: display Agent Controller current state and summary metrics.

    Shows current state, active provider, planner readiness, request count,
    success rate, average latency, and the last 3 request intents.
    """
    print()
    ac  = runtime.agent_controller
    pm  = runtime.provider_manager
    st  = ac.get_status()
    m   = ac.metrics

    state_val = st["state"]
    state_color = {
        "idle":                 lambda t: dim(t),
        "thinking":             lambda t: cyan(t),
        "planning":             lambda t: yellow(t),
        "executing":            lambda t: bold(cyan(t)),
        "waiting_confirmation": lambda t: red(t),
        "waiting_user":         lambda t: yellow(t),
        "completed":            lambda t: green(t),
        "failed":               lambda t: red(t),
        "cancelled":            lambda t: dim(t),
    }.get(state_val, lambda t: t)

    print(bold(cyan("  ┌─ Agent Controller Status ──────────────────────────────────────┐")))
    print(f"  │  State           : {state_color(state_val.upper())}")
    print(f"  │  Total Requests  : {bold(str(st['total_requests']))}")
    print(f"  │  Success Rate    : {green(f'{m.success_rate * 100:.1f}%') if m.success_rate >= 0.8 else yellow(f'{m.success_rate * 100:.1f}%')}")
    _lat_ms_str = f"{st['avg_latency_ms']:.0f}ms"
    print(f"  │  Avg Latency     : {dim(_lat_ms_str)}")
    print(bold(cyan("  │")))

    # Provider info
    avail_providers = pm.available_providers
    best_name, _    = pm.select_provider(task="general")
    print(f"  │  Active Provider : {green(best_name) if best_name else red('none')}")
    print(f"  │  Available       : {', '.join(avail_providers) or dim('(none)')}")
    print(bold(cyan("  │")))

    # Subsystem usage
    print(f"  │  Planner Uses    : {st['planner_uses']}")
    print(f"  │  Memory Uses     : {st['memory_uses']}")
    print(f"  │  Context Uses    : {st['context_uses']}")
    print(f"  │  Vision Uses     : {st['vision_uses']}")
    print(bold(cyan("  │")))

    # Recent request history
    recent_intents  = st.get("recent_intents", [])
    recent_success  = st.get("recent_success", [])
    if recent_intents:
        print(f"  │  Recent Requests :")
        for intent, ok in zip(recent_intents, recent_success):
            icon = green("✔") if ok else red("✘")
            print(f"  │    {icon} {dim(intent)}")
    else:
        print(f"  │  No requests yet.")

    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()


def _print_agent_metrics(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """
    Diagnostic: display full Agent Controller metrics.

    Shows provider usage breakdown, planner/memory/vision usage,
    clarification/confirmation counts, failure count, and average latency.
    """
    print()
    ac     = runtime.agent_controller
    report = ac.get_metrics_report()

    print(bold(cyan("  ┌─ Agent Metrics ─────────────────────────────────────────────────┐")))
    print(f"  │  Total Requests      : {bold(str(report['total_requests']))}")
    print(f"  │  Successful          : {green(str(report['successful_requests']))}")
    print(f"  │  Failed              : {red(str(report['failed_requests']))  if report['failed_requests'] else dim('0')}")
    print(f"  │  Success Rate        : {report['success_rate']}")
    _lat_ms_str2 = f"{report['avg_latency_ms']:.0f}ms"
    print(f"  │  Avg Latency         : {dim(_lat_ms_str2)}")
    print(bold(cyan("  │")))

    print(f"  │  Subsystem Usage:")
    print(f"  │    Planner           : {report['planner_uses']} request(s)")
    print(f"  │    Memory            : {report['memory_uses']} request(s)")
    print(f"  │    Context           : {report['context_uses']} request(s)")
    print(f"  │    Vision            : {report['vision_uses']} request(s)")
    print(f"  │    Clarifications    : {report['clarification_count']}")
    print(f"  │    Confirmations     : {report['confirmation_count']}")
    print(bold(cyan("  │")))

    # Provider usage breakdown
    prov_usage = report.get("provider_usage", {})
    if prov_usage:
        total_prov = sum(prov_usage.values()) or 1
        print(f"  │  Provider Usage:")
        for pname, cnt in sorted(prov_usage.items(), key=lambda x: -x[1]):
            pct  = cnt / total_prov * 100
            bar_w = round(pct / 10)
            bar  = "█" * bar_w + "░" * (10 - bar_w)
            print(f"  │    {pname:<10} {bar} {pct:5.1f}%  ({cnt} req)")
    else:
        print(f"  │  No provider usage recorded yet.")

    # Skill usage breakdown
    skill_uses = report.get("skill_uses", {})
    skill_fail = report.get("skill_failures", {})
    if skill_uses:
        print(bold(cyan("  │")))
        print(f"  │  Skill Usage:")
        for sname, cnt in sorted(skill_uses.items(), key=lambda x: -x[1]):
            fails = skill_fail.get(sname, 0)
            fail_str = f"  {red(f'{fails} fail')}" if fails else ""
            print(f"  │    {sname:<14} {cnt} use(s){fail_str}")

    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()


def _print_skills(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Display all loaded skills in a rich table format."""
    print()
    skills = runtime.skill_manager.list_skills()
    if not skills:
        print(yellow("  [SKILLS] No skills loaded.\n"))
        return

    print(bold(cyan("  ┌─ Loaded Skills ──────────────────────────────────────────────────┐")))
    print(f"  │  {'NAME':<14} {'VER':<7} {'GROUP':<12} {'PRI':<5} {'OK':<5} {'USES':<5} INTENTS")
    print(dim("  │  " + "─" * 68))
    for s in sorted(skills, key=lambda x: (-x.get("priority", 0), x["name"])):
        healthy     = s.get("healthy", False)
        health_str  = green("✔") if healthy else red("✘")
        intents     = s.get("supported_intents", [])
        intents_str = ", ".join(intents[:3])
        if len(intents) > 3:
            intents_str += f" +{len(intents) - 3}"
        print(
            f"  │  {bold(s['name']):<14} "
            f"{dim(s.get('version','?')):<7} "
            f"{dim(s.get('priority_group','?')):<12} "
            f"{s.get('priority',0):<5} "
            f"{health_str:<5} "
            f"{s.get('uses',0):<5} "
            f"{dim(intents_str)}"
        )
    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print(dim(f"  {len(skills)} skill(s) loaded.  Use skill_info <name> for details.\n"))


def _print_skill_info(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
    name: str,
) -> None:
    """Display full detail for a single skill by name."""
    print()
    skill = runtime.skill_manager.get_skill(name)
    if skill is None:
        registered = ", ".join(runtime.skill_manager.registry._skills.keys())
        print(red(f"  [SKILL] No skill named {name!r} is registered."))
        print(dim(f"  Registered: {registered}\n"))
        return

    meta    = skill.metadata()
    stats   = runtime.skill_manager.registry.get_stats(name)
    uses    = stats.get("uses", 0)
    fails   = stats.get("failures", 0)
    avg_lat = round(stats.get("total_latency", 0.0) / uses * 1000, 1) if uses else 0.0
    healthy = meta.get("healthy", False)
    health_str = green("✔  Healthy") if healthy else red("✘  Unhealthy — check dependencies")

    print(bold(cyan(f"  ┌─ Skill: {name} ─────────────────────────────────────────────────┐")))
    print(f"  │  Description    : {meta.get('description','?')}")
    print(f"  │  Version        : {meta.get('version','?')}")
    print(f"  │  Priority Group : {bold(meta.get('priority_group','?'))}")
    print(f"  │  Priority       : {meta.get('priority',0)}")
    print(f"  │  Health         : {health_str}")
    print(bold(cyan("  │")))
    intents = meta.get("supported_intents", [])
    print(f"  │  Supported Intents ({len(intents)}):")
    for intent in intents:
        print(f"  │    {dim('•')} {intent}")
    caps = meta.get("capabilities", [])
    print(bold(cyan("  │")))
    print(f"  │  Capabilities   : {', '.join(caps) if caps else dim('none')}")
    if meta.get("module"):
        print(f"  │  Module         : {dim(meta['module'])}")
    if meta.get("actions"):
        print(f"  │  Actions        : {dim(', '.join(meta['actions'][:8]))}")
    print(bold(cyan("  │")))
    print(f"  │  Runtime Stats  :")
    print(f"  │    Uses         : {uses}")
    print(f"  │    Failures     : {red(str(fails)) if fails else dim('0')}")
    print(f"  │    Avg Latency  : {dim(f'{avg_lat} ms')}")
    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    print()


def _print_reload_skills(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Hot-reload all skills and display a result summary."""
    import time as _time
    print()
    print(dim("  Reloading skills…"))
    t0      = _time.perf_counter()
    result  = runtime.skill_manager.reload()
    # Re-attach so AgentController Stage 7.5 uses the fresh registry
    runtime.agent_controller.attach_skill_manager(runtime.skill_manager)
    elapsed = (_time.perf_counter() - t0) * 1000

    unloaded = result.get("unloaded", [])
    loaded   = result.get("loaded",   [])
    failed   = result.get("failed",   [])

    print(bold(cyan("  ┌─ Skill Reload ──────────────────────────────────────────────────┐")))
    print(f"  │  Unloaded : {dim(str(len(unloaded)))} — {dim(', '.join(unloaded) or 'none')}")
    print(f"  │  Loaded   : {green(str(len(loaded)))} — {green(', '.join(loaded) or 'none')}")
    if failed:
        print(f"  │  Failed   : {red(str(len(failed)))} — {red(', '.join(failed))}")
    print(f"  │  Elapsed  : {dim(f'{elapsed:.0f} ms')}")
    print(bold(cyan("  └───────────────────────────────────────────────────────────────┘")))
    if failed:
        print(yellow(f"  ⚠  {len(failed)} skill(s) failed. Run debug=True for details.\n"))
    else:
        print(green(f"  ✔  All {len(loaded)} skill(s) reloaded successfully.\n"))


def _print_strategy_status(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Display Cognitive Strategy Engine configuration and status."""
    cse = runtime.cognitive_engine
    print()
    print(bold(cyan("  ┌─ Cognitive Strategy Engine ──────────────────────────────────────┐")))
    print(f"  │  Status      : {green('enabled') if cse.enabled else red('disabled')}")
    print(f"  │  Clr threshold: {cse._clr_threshold:.2f}  (below → clarification requested)")
    print(f"  │  Default profile: {cse._default_profile.value}")
    m = cse.metrics
    print(f"  │  Requests    : {m.strategy_requests}")
    print(f"  │  Avg confidence: {m.avg_confidence:.0%}")
    print(f"  │  Avg latency : {m.avg_latency_ms:.2f} ms")
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print(f"  {dim('Use strategy_explain <text> to explain a decision.')}")
    print(f"  {dim('Use strategy_metrics to view full metrics.')}\n")


def _print_strategy_explain(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
    text:    str,
) -> None:
    """Run CognitiveStrategyEngine.explain() on text and display the result."""
    if not text:
        print(yellow("\n  Usage: strategy_explain <your request text>\n"))
        return
    try:
        intent_result = runtime.router.classify(text)
        explanation   = runtime.cognitive_engine.explain(text, intent_result)
        print()
        print(bold(cyan(f"  ┌─ Strategy Explain: \"{text[:55]}\" {'…' if len(text) > 55 else ''}")))
        for line in explanation.splitlines():
            print(f"  │{line}")
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print()
    except Exception as exc:
        print(red(f"\n  [CSE] explain error: {exc}\n"))


def _print_strategy_metrics(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Display full CognitiveMetrics from the Cognitive Strategy Engine."""
    m = runtime.cognitive_engine.metrics
    print()
    print(bold(cyan("  ┌─ Cognitive Strategy Engine — Metrics ─────────────────────────────┐")))
    print(f"  │  Total requests     : {m.strategy_requests}")
    print(f"  │  Avg confidence     : {m.avg_confidence:.0%}")
    print(f"  │  Avg latency        : {m.avg_latency_ms:.2f} ms")
    print(f"  │  Clarifications     : {m.clarification_requests}")
    print(f"  │  Escalations        : {m.escalation_count}")
    print(f"  │  Hybrid strategies  : {m.hybrid_strategy_count}")
    print(f"  │  Planning requests  : {m.planning_requests}")
    print(f"  │  Research requests  : {m.research_requests}")
    print(f"  │  System requests    : {m.system_requests}")
    print(f"  │  Vision requests    : {m.vision_requests}")
    if m.thinking_profile_usage:
        print(f"  │  Profile usage      :")
        for k, v in sorted(m.thinking_profile_usage.items(), key=lambda x: -x[1]):
            print(f"  │    {k:<12} {v}")
    if m.strategy_type_usage:
        print(f"  │  Strategy types     :")
        for k, v in sorted(m.strategy_type_usage.items(), key=lambda x: -x[1]):
            print(f"  │    {k:<12} {v}")
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print()


# ── Phase 10A: Knowledge Engine CLI helpers ───────────────────────────────────

def _print_knowledge_status(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Display KnowledgeEngine configuration and status."""
    ke = runtime.knowledge_engine
    m  = ke.metrics
    print()
    print(bold(cyan("  ┌─ Knowledge Engine (Phase 10A) ────────────────────────────────────┐")))
    print(f"  │  Status          : {green('enabled') if ke.enabled else red('disabled')}")
    print(f"  │  Requests        : {m.knowledge_requests}")
    print(f"  │  Packages        : {m.knowledge_packages}")
    print(f"  │  Avg quality     : {m.avg_quality:.0%}")
    print(f"  │  Avg confidence  : {m.avg_confidence:.0%}")
    print(f"  │  Avg acq time    : {m.avg_acquisition_time_ms:.2f} ms")
    print(f"  │  Graph nodes     : {m.graph_nodes}  edges: {m.graph_edges}")
    print(f"  │  Total claims    : {m.total_claims}")
    print(f"  │  Total evidence  : {m.total_evidence}")
    print(f"  │  Total conflicts : {m.total_conflicts}")
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print(f"  {dim('Use knowledge_explain <text> to decompose a query.')}")
    print(f"  {dim('Use knowledge_package <text> to run the full pipeline.')}\n")


def _print_knowledge_graph(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Display Knowledge Engine graph statistics."""
    m = runtime.knowledge_engine.metrics
    from core.knowledge.graph import KnowledgeGraph
    print()
    print(bold(cyan("  ┌─ Knowledge Graph Summary ─────────────────────────────────────────┐")))
    print(f"  │  Graph version   : {KnowledgeGraph.GRAPH_VERSION}")
    print(f"  │  Lifetime nodes  : {m.graph_nodes}  (cumulative across all packages)")
    print(f"  │  Lifetime edges  : {m.graph_edges}  (cumulative across all packages)")
    print(f"  │  Packages built  : {m.knowledge_packages}")
    if m.source_usage:
        print( "  │  Source usage    :")
        for src, cnt in sorted(m.source_usage.items(), key=lambda x: -x[1]):
            print(f"  │    {src:<14} {cnt}")
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print(f"  {dim('Graph resets per request (in-memory only in Phase 10A).')}\n")


def _print_knowledge_metrics(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Display full KnowledgeMetrics from the Knowledge Engine."""
    m = runtime.knowledge_engine.metrics
    d = m.to_dict()
    print()
    print(bold(cyan("  ┌─ Knowledge Engine — Metrics ──────────────────────────────────────┐")))
    for key, val in d.items():
        if key == "source_usage":
            continue
        label = key.replace("_", " ").capitalize()
        if isinstance(val, float):
            print(f"  │  {label:<28} : {val:.4f}")
        else:
            print(f"  │  {label:<28} : {val}")
    if d.get("source_usage"):
        print( "  │  Source usage               :")
        for src, cnt in sorted(d["source_usage"].items(), key=lambda x: -x[1]):
            print(f"  │    {src:<20} {cnt}")
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print()


def _print_knowledge_explain(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
    text:    str,
) -> None:
    """Run KnowledgePlanner decomposition and display sub-questions."""
    if not text:
        print(yellow("\n  Usage: knowledge_explain <your request text>\n"))
        return
    try:
        intent_result = runtime.router.classify(text)
        explanation   = runtime.knowledge_engine.explain(text, intent_result)
        print()
        print(bold(cyan(f"  ┌─ Knowledge Explain: \"{text[:55]}\" {'…' if len(text) > 55 else ''}")))
        for line in explanation.splitlines():
            print(f"  │  {line}")
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print()
    except Exception as exc:
        print(red(f"\n  [KE] explain error: {exc}\n"))


def _print_knowledge_package(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
    text:    str,
) -> None:
    """Run full KnowledgeEngine.acquire() pipeline and display the KnowledgePackage."""
    if not text:
        print(yellow("\n  Usage: knowledge_package <your request text>\n"))
        return
    try:
        import time as _time
        intent_result = runtime.router.classify(text)
        t0     = _time.perf_counter()
        package = runtime.knowledge_engine.acquire(
            goal          = text,
            intent_result = intent_result,
            runtime       = runtime,
        )
        elapsed = (_time.perf_counter() - t0) * 1000
        q = package.knowledge_quality
        print()
        print(bold(cyan(f"  ┌─ Knowledge Package: \"{text[:50]}\" {'…' if len(text) > 50 else ''}")))
        print(f"  │  Package ID      : {package.package_id}")
        print(f"  │  Summary         : {package.summary[:90]}")
        print(f"  │  Confidence      : {package.confidence:.0%}")
        print(f"  │  Quality score   : {q.score:.0%}  (coverage {q.coverage_ratio:.0%})")
        print(f"  │  Sources         : {q.source_count}  evidence: {q.evidence_count}  claims: {len(package.claims)}")
        print(f"  │  Conflicts       : {len(package.conflicts)}")
        print(f"  │  Next step       : {package.recommended_next_step[:80]}")
        print(f"  │  Analysis time   : {elapsed:.1f} ms")
        if package.claims:
            print( "  │  Claims          :")
            for i, c in enumerate(package.claims[:3], 1):
                print(f"  │    {i}. [{c.source.value}] {c.claim[:70]} (conf={c.confidence:.0%})")
        if package.confidence_history:
            print( "  │  Confidence trail:")
            for snap in package.confidence_history:
                print(f"  │    {snap.stage:<12} → {snap.value:.0%}  {snap.reason[:50]}")
        print(f"  │  Graph           : v{package.graph_snapshot.get('graph_version', '?')}  "
              f"nodes={package.graph_snapshot.get('node_count', 0)}  "
              f"edges={package.graph_snapshot.get('edge_count', 0)}")
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print()
    except Exception as exc:
        print(red(f"\n  [KE] package error: {exc}\n"))

def _print_knowledge_sources(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Display AdapterRegistry — registered adapters, capabilities, enabled status."""
    ke = runtime.knowledge_engine
    try:
        registry_dict = ke.registry.to_dict()
        print()
        print(bold(cyan("  ┌─ Knowledge Sources — Adapter Registry ────────────────────────────┐")))
        print(f"  │  Registered : {registry_dict.get('registered', 0)}  "
              f"Enabled : {registry_dict.get('enabled', 0)}")
        print(dim("  │  " + "─" * 62))
        adapters = registry_dict.get("adapters", {})
        if adapters:
            for name, info in adapters.items():
                status = green("enabled") if info.get("enabled") else red("disabled")
                health = green("✓") if info.get("health") else yellow("–")
                print(
                    f"  │  {health} {bold(name.ljust(14))} {status.ljust(14)} "
                    f"prio={info.get('priority','?'):<4} "
                    f"parallel={'✓' if info.get('supports_parallel') else '✗'}  "
                    f"recency={'✓' if info.get('supports_recency') else '✗'}  "
                    f"citations={'✓' if info.get('supports_citations') else '✗'}"
                )
                # Show search paths for document/file adapters
                for path_key in ("search_paths",):
                    paths = info.get(path_key, [])
                    if paths:
                        for p in paths[:2]:
                            print(f"  │    {dim('→')} {dim(p)}")
        else:
            print(f"  │  {yellow('No adapters registered.')}")
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print(f"  {dim('Use knowledge_adapter_status for per-adapter health and latency.')}  \n")
    except Exception as exc:
        print(red(f"\n  [KE] sources error: {exc}\n"))


def _print_knowledge_scan(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Run LocalDocumentAdapter + LocalFileAdapter and report results."""
    import time as _time
    ke = runtime.knowledge_engine
    print()
    print(bold(cyan("  ┌─ Knowledge Scan ───────────────────────────────────────────────────┐")))
    try:
        from core.knowledge.adapters.document import LocalDocumentAdapter
        from core.knowledge.adapters.files    import LocalFileAdapter

        doc_adapter  = ke.registry.get("document")
        file_adapter = ke.registry.get("local_files")

        for adapter, label in [
            (doc_adapter,  "LocalDocumentAdapter"),
            (file_adapter, "LocalFileAdapter"),
        ]:
            if adapter is None:
                print(f"  │  {yellow(label)}: not registered")
                continue
            if not adapter.enabled:
                print(f"  │  {yellow(label)}: disabled (no search_paths configured)")
                continue
            t0 = _time.perf_counter()
            items = adapter.acquire(goal="", runtime=runtime)
            elapsed = (_time.perf_counter() - t0) * 1000
            status = green(f"{len(items)} items") if items else dim("0 items")
            print(f"  │  {bold(label)}: {status} in {elapsed:.1f} ms")
            for item in items[:3]:
                print(f"  │    • {item.title[:70]}")
            if len(items) > 3:
                print(f"  │    … +{len(items) - 3} more")

        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print(f"  {dim('Configure document_search_paths / file_search_paths in config.json')}\n")
    except Exception as exc:
        print(red(f"  [KE] scan error: {exc}"))
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))


def _print_knowledge_search(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
    text:    str,
) -> None:
    """Run full acquisition pipeline for a query and display acquisition result."""
    if not text:
        print(yellow("\n  Usage: knowledge_search <your query text>\n"))
        return
    import time as _time
    ke = runtime.knowledge_engine
    try:
        from core.knowledge.request  import KnowledgeRequest
        from core.knowledge.defaults import KnowledgeSource

        request = KnowledgeRequest(
            request_id                  = KnowledgeRequest.make_id(),
            goal                        = text,
            sub_questions               = (text,),
            required_sources            = (KnowledgeSource.MEMORY, KnowledgeSource.CONTEXT),
            optional_sources            = (),
            max_sources                 = 5,
            requires_recency            = True,
            requires_multiple_sources   = False,
            requires_citations          = False,
            requires_conflict_detection = False,
            requires_validation         = False,
        )
        t0     = _time.perf_counter()
        result = ke._acquisition_manager.run(request, runtime)
        elapsed = (_time.perf_counter() - t0) * 1000

        print()
        print(bold(cyan(f"  ┌─ Knowledge Search: \"{text[:50]}\" {'…' if len(text) > 50 else ''}")))
        print(f"  │  Total evidence  : {result.total_evidence}")
        print(f"  │  Parallel used   : {'yes' if result.parallel_used else 'no'}")
        print(f"  │  Total time      : {elapsed:.1f} ms")
        if result.adapter_timings:
            print("  │  Per-adapter     :")
            for name, ms in sorted(result.adapter_timings.items()):
                count  = result.adapter_evidence_counts.get(name, 0)
                status = green(f"{count} items") if count else dim("0 items")
                print(f"  │    {name:<20} {status} in {ms:.1f} ms")
        if result.adapter_failures:
            print("  │  Failures        :")
            for name, err in result.adapter_failures.items():
                print(f"  │    {red(name)}: {err[:60]}")
        if result.items:
            print("  │  Top evidence    :")
            for item in result.items[:4]:
                print(f"  │    [{item.source.value}] {item.title[:65]}")
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print()
    except Exception as exc:
        print(red(f"\n  [KE] search error: {exc}\n"))


def _print_knowledge_adapter_status(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Show per-adapter health, latency, and failure counts from AcquisitionMetrics."""
    ke = runtime.knowledge_engine
    try:
        acq_m = ke.acquisition_metrics
        d     = acq_m.to_dict()
        print()
        print(bold(cyan("  ┌─ Adapter Status ───────────────────────────────────────────────────┐")))
        print(f"  │  Total runs      : {d['total_runs']}  "
              f"(parallel={d['parallel_runs']}  sequential={d['sequential_runs']})")
        print(f"  │  Parallel eff.   : {d['parallel_efficiency']:.0%}")
        print(f"  │  Avg acq time    : {d['avg_acquisition_time_ms']:.2f} ms")
        print(f"  │  Docs scanned    : {d['documents_scanned']}  "
              f"Files scanned: {d['files_scanned']}")
        per = d.get("per_adapter", {})
        if per:
            print(dim("  │  " + "─" * 62))
            for name, info in sorted(per.items()):
                fail_rate = info.get("failure_rate", 0)
                status_fn = red if fail_rate > 0.5 else (yellow if fail_rate > 0 else green)
                print(
                    f"  │  {bold(name.ljust(18))}"
                    f"  reqs={info['requests']:<5}"
                    f"  fails={status_fn(str(info['failures'])):<5}"
                    f"  evidence={info['evidence']:<6}"
                    f"  avg={info['avg_latency_ms']:.1f}ms"
                )
        else:
            print(f"  │  {dim('No adapter activity recorded yet.')}")
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print()
    except Exception as exc:
        print(red(f"\n  [KE] adapter status error: {exc}\n"))


def _print_knowledge_acquisition_metrics(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Show full AcquisitionMetrics table."""
    ke = runtime.knowledge_engine
    try:
        d = ke.acquisition_metrics.to_dict()
        print()
        print(bold(cyan("  ┌─ Acquisition Metrics ──────────────────────────────────────────────┐")))
        top_keys = [
            "total_runs", "total_evidence", "parallel_runs",
            "sequential_runs", "parallel_efficiency",
            "avg_acquisition_time_ms", "documents_scanned", "files_scanned",
        ]
        for key in top_keys:
            val = d.get(key, 0)
            label = key.replace("_", " ").capitalize()
            if isinstance(val, float):
                print(f"  │  {label:<30} : {val:.4f}")
            else:
                print(f"  │  {label:<30} : {val}")
        per = d.get("per_adapter", {})
        if per:
            print(dim("  │  " + "─" * 62))
            print("  │  Per-adapter breakdown:")
            for name, info in sorted(per.items()):
                print(
                    f"  │    {name:<18} "
                    f"requests={info['requests']:<5}  "
                    f"failures={info['failures']:<5}  "
                    f"evidence={info['evidence']:<6}  "
                    f"avg_latency={info['avg_latency_ms']:.1f}ms  "
                    f"fail_rate={info['failure_rate']:.0%}"
                )
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print()
    except Exception as exc:
        print(red(f"\n  [KE] acquisition metrics error: {exc}\n"))



# ══════════════════════════════════════════════════════════════════════════════
# Document Intelligence Engine CLI helpers  (Phase 11)
# ══════════════════════════════════════════════════════════════════════════════

def _get_die(runtime: "ORBITRuntime") -> "DocumentIntelligenceEngine":  # type: ignore[name-defined]
    """Return the DIE instance from the document adapter (if available)."""
    try:
        ke  = runtime.knowledge_engine
        doc = ke.registry.get("document")
        if doc and hasattr(doc, "_die") and doc._die:
            return doc._die
    except Exception:
        pass
    # Fallback: create a fresh instance with default config
    return DocumentIntelligenceEngine()


# ─────────────────────────────────────────────────────────────────────────────
# Phase 12 — Reflection Engine CLI helpers
# ─────────────────────────────────────────────────────────────────────────────

def _print_reflection_status(runtime: "ORBITRuntime") -> None:
    """Print Reflection Engine configuration and rule list."""
    status = runtime.reflection_engine.status()
    print()
    print(bold("  Reflection Engine — Status"))
    print(dim("  " + "─" * 60))
    print(f"  Enabled           : {status['enabled']}")
    print(f"  Version           : {status['version']}")
    print(f"  Minimum quality   : {status['minimum_quality']}")
    print(f"  Minimum confidence: {status['minimum_confidence']}")
    print(f"  Require citations : {status['require_citations']}")
    print(f"  Strict mode       : {status['strict_mode']}")
    print()
    print(bold("  Rules (evaluated in priority order):"))
    for r in status.get("rules", []):
        print(f"    {r['name']:<30} {dim(r['description'])}")
    print()


def _print_reflection_metrics(runtime: "ORBITRuntime") -> None:
    """Print Reflection Engine runtime counters."""
    m = runtime.reflection_engine.metrics.to_dict()
    print()
    print(bold("  Reflection Engine — Metrics"))
    print(dim("  " + "─" * 60))
    print(f"  Reflections       : {m['reflections']}")
    print(f"  Avg quality       : {m['avg_quality']:.4f}")
    print(f"  Avg time          : {m['avg_reflection_time_ms']:.3f} ms")
    print()
    print(bold("  Action Distribution:"))
    for action, count in m.get("action_distribution", {}).items():
        print(f"    {action:<25} {count}")
    print()
    print(bold("  Quality Distribution:"))
    for tier, count in m.get("quality_distribution", {}).items():
        print(f"    {tier:<25} {count}")
    print()


def _print_reflection_explain(runtime: "ORBITRuntime", text: str) -> None:
    """Run a full reflection on the provided text and print the report."""
    if not text:
        print(yellow("\n  Usage: reflection_explain \"<response text>\"\n"))
        return
    goal = text[:120]   # Use beginning of text as synthetic goal
    print()
    print(bold("  Reflection Engine — Explain"))
    print(dim("  " + "─" * 60))
    explanation = runtime.reflection_engine.explain(goal, text)
    for line in explanation.splitlines():
        print(f"  {line}")
    print()


def _print_reflection_validate(runtime: "ORBITRuntime", text: str) -> None:
    """Run a quick pass/fail validation on the provided text."""
    if not text:
        print(yellow("\n  Usage: reflection_validate \"<response text>\"\n"))
        return
    goal   = text[:120]
    result = runtime.reflection_engine.validate(goal, text)
    status = green("PASS") if result["passed"] else red("FAIL")
    print()
    print(bold("  Reflection Engine — Validate"))
    print(dim("  " + "─" * 60))
    print(f"  Result            : [{status}]")
    print(f"  Action            : {result['action'].upper()}")
    print(f"  Quality score     : {result['quality_score']:.4f}")
    print(f"  Goal satisfied    : {result['goal_satisfied']}")
    print(f"  Conflicts found   : {result['conflicts_found']}")
    print(f"  Missing citations : {result['missing_citations']}")
    print(f"  Reflection time   : {result['reflection_time_ms']:.3f} ms")
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Phase 13 — User Intelligence & Personalization display helpers
# ══════════════════════════════════════════════════════════════════════════════

def _print_user_status(runtime: "ORBITRuntime") -> None:
    """Show User Intelligence System status and summary counters."""
    le  = runtime.learning_engine
    met = le.get_metrics()
    print()
    print(bold(cyan("  ┌─ NEMO User Intelligence — Status ──────────────────────┐")))
    print(f"  │  Enabled               : {green('yes') if le.enabled else red('no')}")
    print(f"  │  Learning active       : {green('yes') if le.learning_enabled else red('no')}")
    print(f"  │  UI Version            : {met.get('ui_version', '?')}")
    print(dim("  │"))
    print(f"  │  Observations          : {met.get('observations', 0)}")
    print(f"  │  Stable patterns       : {met.get('stable_patterns', 0)}")
    print(f"  │  Verified patterns     : {met.get('verified_patterns', 0)}")
    print(f"  │  Candidate patterns    : {met.get('candidate_patterns', 0)}")
    print(f"  │  Preferences updated   : {met.get('preference_updates', 0)}")
    print(f"  │  Model pref. updates   : {met.get('model_preference_updates', 0)}")
    print(f"  │  Avg learning latency  : {met.get('avg_learning_latency_ms', 0.0):.3f} ms")
    print(f"  │  Storage failures      : {met.get('storage_failures', 0)}")
    print(f"  │  Redactions            : {met.get('redactions', 0)}")
    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print()


def _print_user_profile(runtime: "ORBITRuntime") -> None:
    """Show the learned user profile snapshot."""
    profile = runtime.learning_engine.get_profile()
    p       = profile.to_dict()
    print()
    print(bold(cyan("  ┌─ NEMO User Profile ─────────────────────────────────────────┐")))

    def row(label: str, value: object) -> None:
        v = str(value) if value else dim("(not yet learned)")
        print(f"  │  {label:<26} {v}")

    row("Preferred browser",   p.get("preferred_browser"))
    row("Preferred editor",    p.get("preferred_editor"))
    row("Preferred terminal",  p.get("preferred_terminal"))
    row("Preferred music app", p.get("preferred_music_app"))
    row("Preferred shell",     p.get("preferred_shell"))
    row("Preferred workspace", p.get("preferred_workspace"))

    favs = p.get("favorite_commands") or []
    if favs:
        print(dim("  │"))
        print(dim("  │  Favourite commands (by frequency):"))
        for i, cmd in enumerate(favs[:7], 1):
            print(f"  │    {i}. {cmd}")

    model_prefs = p.get("model_preferences") or {}
    if model_prefs:
        print(dim("  │"))
        print(dim("  │  Task-scoped model preferences (advisory):"))
        for cap, sig in model_prefs.items():
            prov = sig.get("preferred_provider", "?")
            conf = sig.get("confidence", 0.0)
            obs  = sig.get("observations", 0)
            print(f"  │    {cap:<16} provider={prov}  confidence={conf:.2f}  obs={obs}")

    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print()


def _print_user_habits(runtime: "ORBITRuntime") -> None:
    """Show all detected behavioural habits with confidence."""
    from core.user_intelligence.defaults import PatternState
    habits = runtime.learning_engine._habits.get_active_habits(PatternState.CANDIDATE)
    print()
    print(bold(cyan("  ┌─ NEMO Learned Habits ───────────────────────────────────────┐")))
    if not habits:
        print(dim("  │  No habits detected yet."))
    else:
        print(f"  │  {'Action':<32} {'State':<10} {'Freq':>5} {'Confidence':>10}")
        print(dim("  │  " + "─" * 62))
        for h in habits[:20]:
            state_color = (
                green  if h.state.value == "stable"   else
                yellow if h.state.value == "verified" else
                dim
            )
            print(f"  │  {h.action:<32} {state_color(h.state.value):<10}  {h.frequency:>4}  {h.confidence:>9.2%}")
    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print()


def _print_user_preferences(runtime: "ORBITRuntime") -> None:
    """Show all learned preferences with confidence lifecycle state."""
    prefs = runtime.learning_engine._preferences.get_all()
    print()
    print(bold(cyan("  ┌─ NEMO Learned Preferences ──────────────────────────────────┐")))
    if not prefs:
        print(dim("  │  No preferences detected yet."))
    else:
        print(f"  │  {'Key':<24} {'Value':<20} {'State':<10} {'Conf':>6}  {'Obs':>4}")
        print(dim("  │  " + "─" * 70))
        for key, pref in sorted(prefs.items()):
            state_color = (
                green  if pref.state.value == "stable"   else
                yellow if pref.state.value == "verified" else
                dim
            )
            val = pref.value[:18]
            print(
                f"  │  {key:<24} {val:<20} "
                f"{state_color(pref.state.value):<10} "
                f"{pref.confidence:>5.2%}  {pref.observations:>4}"
            )
    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print()


def _print_user_workflows(runtime: "ORBITRuntime") -> None:
    """Show detected command-sequence workflows."""
    from core.user_intelligence.defaults import PatternState
    workflows = runtime.learning_engine._workflows.get_all_workflows()
    print()
    print(bold(cyan("  ┌─ NEMO Detected Workflows ───────────────────────────────────┐")))
    if not workflows:
        print(dim("  │  No workflows detected yet."))
    else:
        for wf in workflows[:15]:
            state_color = (
                green  if wf.state.value == "stable"   else
                yellow if wf.state.value == "verified" else
                dim
            )
            steps = " → ".join(s.command for s in wf.steps[:4])
            destructive = red(" [DESTRUCTIVE]") if wf.has_destructive else ""
            print(f"  │  {bold(wf.name)}{destructive}")
            print(f"  │    Steps     : {steps}")
            print(f"  │    State     : {state_color(wf.state.value)}  Confidence: {wf.confidence:.2%}  Freq: {wf.frequency}")
            print(dim("  │"))
    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print()


def _print_user_predictions(runtime: "ORBITRuntime") -> None:
    """Show predicted next actions (advisory only — never executed automatically)."""
    preds = runtime.learning_engine.get_predictions()
    print()
    print(bold(cyan("  ┌─ NEMO Next-Action Predictions (advisory) ───────────────────┐")))
    if not preds:
        print(dim("  │  No predictions available yet. Keep using NEMO to learn."))
    else:
        for i, p in enumerate(preds[:10], 1):
            print(f"  │  {i}. {bold(p.action)}")
            print(f"  │     Confidence : {p.confidence:.2%}  Source: {p.source}")
            print(f"  │     Reason     : {dim(p.reason[:80])}")
            print(dim("  │"))
    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print(dim("  ℹ  Predictions are advisory only. NEMO never executes them automatically."))
    print()


def _print_user_recommendations(runtime: "ORBITRuntime") -> None:
    """Show current non-intrusive recommendations."""
    recs = runtime.learning_engine.get_recommendations()
    print()
    print(bold(cyan("  ┌─ NEMO User Recommendations (advisory) ──────────────────────┐")))
    if not recs:
        print(dim("  │  No recommendations available yet."))
    else:
        for i, r in enumerate(recs, 1):
            print(f"  │  {i}. [{r.rec_type.label()}] {bold(r.text)}")
            print(f"  │     Confidence : {r.confidence:.2%}  Action: {dim(r.action[:50])}")
            print(f"  │     Reason     : {dim(r.reason[:70])}")
            print(dim("  │"))
    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print(dim("  ℹ  Recommendations are advisory only. They are never executed automatically."))
    print()


def _print_user_metrics(runtime: "ORBITRuntime") -> None:
    """Show full User Intelligence runtime metrics."""
    met = runtime.learning_engine.get_metrics()
    print()
    print(bold(cyan("  ┌─ NEMO User Intelligence Metrics ────────────────────────────┐")))
    for key, val in met.items():
        print(f"  │  {key:<36} {val}")
    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print()


def _print_user_model_signals(runtime: "ORBITRuntime") -> None:
    """Show task-scoped model preference signals (advisory — ModelRouter is authoritative)."""
    signals = runtime.learning_engine._preferences.get_all_model_signals()
    print()
    print(bold(cyan("  ┌─ NEMO Model Preference Signals (advisory) ──────────────────┐")))
    if not signals:
        print(dim("  │  No model preference signals learned yet."))
    else:
        print(dim("  │  These are advisory signals. ModelRouter remains the sole authority."))
        print(dim("  │"))
        print(f"  │  {'Capability':<16} {'Provider':<12} {'Model':<32} {'Conf':>6} {'Obs':>5}")
        print(dim("  │  " + "─" * 72))
        for cap, sig in sorted(signals.items()):
            prov  = (sig.preferred_provider or "?")[:10]
            model = (sig.preferred_model    or "?")[:30]
            print(
                f"  │  {cap:<16} {prov:<12} {model:<32} "
                f"{sig.confidence:>5.2%} {sig.observations:>5}"
            )
    print(bold(cyan("  └────────────────────────────────────────────────────────────┘")))
    print()


def _print_document_parse(
    path_str: str,
) -> None:
    """Parse a document with the DIE and display a full structured summary."""
    import time as _time
    from pathlib import Path as _Path

    if not path_str:
        print(yellow("\n  Usage: document_parse <path>\n"))
        return

    path = _Path(path_str)
    die  = DocumentIntelligenceEngine()
    t0   = _time.perf_counter()
    doc  = die.process(path)
    elapsed = (_time.perf_counter() - t0) * 1000

    print()
    print(bold(cyan("  ┌─ Document Intelligence — Full Parse ──────────────────────────────┐")))
    print(f"  │  File     : {bold(path.name)}")
    print(f"  │  Format   : {doc.fmt}   MIME: {doc.mime_type}")
    print(f"  │  Title    : {doc.title[:70]}")
    print(f"  │  Author   : {doc.author or dim('—')}")
    print(f"  │  Language : {doc.language}   Pages: {doc.page_count}")
    print(f"  │  Hash     : {doc.content_hash}")
    print(f"  │  Sections : {doc.section_count}   Tables: {doc.table_count}  "
          f"Images: {doc.image_count}   Chunks: {doc.chunk_count}")
    print(f"  │  Parsed in: {elapsed:.1f} ms")
    if doc.metadata:
        print(dim("  │  " + "─" * 62))
        for k, v in list(doc.metadata.items())[:6]:
            print(f"  │  {k:<22}: {str(v)[:50]}")
    if doc.is_empty:
        print(yellow("  │  (empty document — no sections extracted)"))
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print()


def _print_document_summary(
    path_str: str,
) -> None:
    """Show a brief human-readable summary of a document."""
    from pathlib import Path as _Path

    if not path_str:
        print(yellow("\n  Usage: document_summary <path>\n"))
        return

    path = _Path(path_str)
    die  = DocumentIntelligenceEngine()
    doc  = die.process(path)

    print()
    print(bold(cyan("  ┌─ Document Summary ─────────────────────────────────────────────────┐")))
    print(f"  │  {bold(doc.title[:68])}")
    print(f"  │  {dim(path.name)} — {doc.fmt.upper()} — {doc.page_count} page(s) — lang: {doc.language}")
    if doc.author:
        print(f"  │  Author  : {doc.author[:68]}")
    if doc.subject:
        print(f"  │  Subject : {doc.subject[:68]}")
    print(dim("  │  " + "─" * 62))
    print(f"  │  Sections ({doc.section_count}):")
    for s in doc.sections[:5]:
        indent = "  " * max(0, s.level - 1)
        lvl    = f"H{s.level}" if s.level > 0 else "body"
        print(f"  │    {indent}[{dim(lvl)}] {(s.title or '(no title)')[:60]}")
    if doc.section_count > 5:
        print(f"  │    … +{doc.section_count - 5} more sections")
    if doc.table_count:
        print(dim("  │  " + "─" * 62))
        print(f"  │  Tables ({doc.table_count}):")
        for t in doc.tables[:3]:
            print(f"  │    {t.row_count} rows × {t.col_count} cols  {('caption: ' + t.caption) if t.caption else ''}")
    if doc.image_count:
        print(dim("  │  " + "─" * 62))
        print(f"  │  Images ({doc.image_count}):")
        for img in doc.images[:3]:
            print(f"  │    {(img.caption or img.alt_text or img.reference)[:70]}")
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print()


def _print_document_structure(
    path_str: str,
) -> None:
    """Show the full section hierarchy for a document."""
    from pathlib import Path as _Path

    if not path_str:
        print(yellow("\n  Usage: document_structure <path>\n"))
        return

    path = _Path(path_str)
    die  = DocumentIntelligenceEngine()
    doc  = die.process(path)

    print()
    print(bold(cyan("  ┌─ Document Structure ───────────────────────────────────────────────┐")))
    print(f"  │  {bold(doc.title[:68])}  ({doc.section_count} sections)")
    print(dim("  │  " + "─" * 62))
    if not doc.sections:
        print(yellow("  │  No sections detected."))
    for i, s in enumerate(doc.sections, 1):
        indent  = "  " * max(0, s.level)
        lvl_str = f"[H{s.level}]" if s.level > 0 else "[body]"
        words   = len(s.content.split())
        print(
            f"  │  {dim(str(i).rjust(3))}.  {indent}{dim(lvl_str)} "
            f"{(s.title or '(no title)')[:55]}  {dim(f'{words} words')}"
        )
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print()


def _print_document_chunks(
    path_str: str,
) -> None:
    """Show all chunks and their metadata."""
    from pathlib import Path as _Path

    if not path_str:
        print(yellow("\n  Usage: document_chunks <path>\n"))
        return

    path = _Path(path_str)
    die  = DocumentIntelligenceEngine()
    doc  = die.process(path)

    print()
    print(bold(cyan("  ┌─ Document Chunks ──────────────────────────────────────────────────┐")))
    print(f"  │  {bold(doc.title[:68])}  ({doc.chunk_count} chunks)")
    print(dim("  │  " + "─" * 62))
    if not doc.chunks:
        print(yellow("  │  No chunks produced."))
    for ch in doc.chunks[:30]:
        flags: list[str] = []
        if ch.is_table:
            flags.append("table")
        if ch.is_code:
            flags.append("code")
        if ch.is_list:
            flags.append("list")
        flag_str = f"  [{', '.join(flags)}]" if flags else ""
        print(
            f"  │  [{dim(str(ch.chunk_index).rjust(3))}] "
            f"{(ch.section_title or '—')[:40].ljust(40)} "
            f"~{ch.token_count}tok{flag_str}"
        )
    if doc.chunk_count > 30:
        print(f"  │  … +{doc.chunk_count - 30} more chunks")
    print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
    print()


def _print_document_metrics(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Show DocumentIntelligenceEngine runtime metrics."""
    try:
        die = _get_die(runtime)
        d   = die.metrics.to_dict()
        print()
        print(bold(cyan("  ┌─ Document Intelligence Metrics ────────────────────────────────────┐")))
        top_keys = [
            "documents_parsed", "pages_processed", "sections_detected",
            "tables_extracted", "images_extracted", "chunks_created",
            "parse_failures", "avg_parse_time_ms",
        ]
        for key in top_keys:
            val   = d.get(key, 0)
            label = key.replace("_", " ").capitalize()
            if isinstance(val, float):
                print(f"  │  {label:<30} : {val:.3f}")
            else:
                print(f"  │  {label:<30} : {val}")
        by_fmt = d.get("by_format", {})
        if by_fmt:
            print(dim("  │  " + "─" * 62))
            print("  │  By format:")
            for fmt, cnt in sorted(by_fmt.items()):
                print(f"  │    {fmt:<18} : {cnt}")
        print(bold(cyan("  └──────────────────────────────────────────────────────────────────┘")))
        print()
    except Exception as exc:
        print(red(f"\n  [DIE] metrics error: {exc}\n"))


def _print_intent_history(
    runtime: "ORBITRuntime",  # type: ignore[name-defined]
) -> None:
    """Pretty-print the rolling intent history from runtime.intent_history."""
    print()
    history = list(runtime.intent_history)
    if not history:
        print(yellow("  [INTENT] No history yet. Run some commands first.\n"))
        return

    print(bold(cyan(f"  Intent History — last {len(history)} classification(s)")))
    print(dim("  " + "─" * 62))
    for i, r in enumerate(reversed(history), 1):
        conf_color = green if r.confidence >= 0.85 else (
            yellow if r.confidence >= 0.60 else red
        )
        entities_str = (
            f"  [{', '.join(r.entities[:3])}]" if r.entities else ""
        )
        print(
            f"  {dim(str(i).rjust(3))}. "
            f"{bold(r.intent.ljust(22))} "
            f"{conf_color(f'{r.confidence:.2f}')}  "
            f"{dim(r.source.ljust(8))}"
            f"{dim(entities_str)}"
        )
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Interactive CLI
# ══════════════════════════════════════════════════════════════════════════════
def _print_voice_status(voice: Optional["VoiceEngine"]) -> None:

    """Pretty-print VoiceEngine status (v2 — includes state machine + active voice)."""
    print()
    if voice is None:
        print(yellow("  [VOICE] Not started — type 'voice on' to activate."))
        print()
        return
    s = voice.status()
    print(bold(cyan("  NEMO Voice Engine  v2")))
    print(dim("  " + "─" * 52))

    def row(label: str, value: object) -> None:
        val = str(value) if value is not None else dim("(none)")
        print(f"  {cyan(label + ':'):<28} {val}")

    state_col = {
        "idle": dim, "listening": cyan, "processing": yellow,
        "speaking": green, "executing": bold,
    }.get(s["state"], str)

    row("Running",       green("yes") if s["running"] else red("no"))
    row("State",         state_col(s["state"]))
    row("Is speaking",   yellow("yes") if s["is_speaking"] else dim("no"))
    row("Mic available", green("yes") if s["mic_available"] else yellow("no (CLI mode)"))
    row("VOICE_MODE",    bold(s["voice_mode"]))
    row("Active voice",  cyan(s["active_voice"]))
    row("TTS engine",    s["tts_engine"])
    row("STT engine",    s["stt_engine"])
    row("Wake words",    ", ".join(s["wake_words"]))
    row("Cooldown",      f"{s['cooldown_s']}s")
    row("Interrupted",   yellow("yes") if s["interrupted"] else dim("no"))
    print(dim("\n  Say 'hey orbit <command>' or type 'listen' for one-shot input."))
    print()


def _print_voices(voice: Optional["VoiceEngine"]) -> None:
    """Pretty-print all installed Windows SAPI voices."""
    print()
    if voice is None:
        # Enumerate without a running engine
        try:
            from core.voice_engine import _Pyttsx3TTS
            voices = _Pyttsx3TTS.enumerate_voices()
        except Exception:
            voices = []
    else:
        voices = voice.list_voices()

    active_id = None
    if voice is not None:
        active_id = voice.settings.get("tts", {}).get("offline", {}).get("voice_id")

    print(bold(cyan("  Installed Windows SAPI Voices")))
    print(dim("  " + "─" * 60))
    if not voices:
        print(yellow("  No voices found."))
        print()
        return

    _GENDER_COL = {"female": green, "male": cyan, "unknown": dim}
    for i, v in enumerate(voices, 1):
        gender_fn = _GENDER_COL.get(v["gender"], str)
        active    = " ◀ active" if v["id"] == active_id else ""
        print(
            f"  {dim(str(i)+'.'+''):5}"
            f" {cyan(v['name']):<36}"
            f" {gender_fn(f'[{v["gender"]}]'):<18}"
            f"{green(active)}"
        )
    print()
    print(dim("  Use 'set voice <name>' to switch voice."))
    print(dim("  Example: set voice zira"))
    print()


# ══════════════════════════════════════════════════════════════════════════════
# Direct-speak helper  — routes 'speak <text>' without starting full engine
# ══════════════════════════════════════════════════════════════════════════════

def _speak_direct(text: str, voice_engine: Optional["VoiceEngine"]) -> None:
    """
    Speak *text* via TTS, bypassing NLP/planner completely.

    Strategy
    --------
    * If VoiceEngine is running: reuse its TTS thread (thread-safe).
      FIX 2 (revised): Uses Queue.join() for a race-free synchronous wait.
      Queue.join() blocks until every item queued via put() has a matching
      task_done(), which the TTS worker calls exactly after tts.say() returns.
      A daemon thread enforces a 30-second timeout so the CLI never hangs.
    * Otherwise: spin up a temporary pyttsx3 instance directly (blocking).
      This means 'speak' works even before 'voice on' is called.
    """
    if voice_engine is not None and voice_engine.is_running:
        print(cyan("  [VOICE] Queueing speech…"))
        voice_engine.speak(text, priority=False)

        # FIX 2 (revised): Queue.join() is the canonical race-free wait.
        # It blocks until ALL items in _tts_queue have been task_done()'d,
        # which the TTS worker does after each tts.say() completes.
        # We run it in a daemon thread so we can impose a hard 30-second timeout.
        _done = threading.Event()

        def _queue_join():
            voice_engine._tts_queue.join()
            _done.set()

        _jt = threading.Thread(target=_queue_join, daemon=True, name="orbit-speak-wait")
        _jt.start()

        # Poll with drain_print_queue() so [VOICE] logs appear in real time
        remaining = 30.0
        while not _done.wait(timeout=0.1):
            voice_engine.drain_print_queue()
            remaining -= 0.1
            if remaining <= 0:
                print(yellow("  [VOICE] Speech wait timed out (30 s)."))
                break

        voice_engine.drain_print_queue()
        print(dim("  [VOICE] Speech complete."))
        return

    # Standalone TTS (no full engine needed)
    print(cyan("  [VOICE] Speaking requested text (standalone TTS)…"))
    try:
        from core.voice_engine import _Pyttsx3TTS
        tts = _Pyttsx3TTS()           # auto-selects female voice
        tts.say(text)
        print(dim("  [VOICE] Done."))
    except Exception as exc:
        print(red(f"  [VOICE] TTS error: {exc}"))
        print(yellow("  [VOICE] Tip: run 'voice on' first if pyttsx3 is unavailable."))


def _make_cli_confirmation_fn() -> "Callable[[str], bool]":
    """
    Return a confirmation callback for use in AgentRequest.metadata.

    The callback prompts the user in the terminal before a dangerous step
    executes.  Returning False cancels the active goal.
    """
    def _confirmation_fn(description: str) -> bool:
        print(f"\n  {yellow(chr(9888))}  Dangerous step requires confirmation:")
        print(f"     {bold(description)}")
        try:
            answer = input("  Proceed? [yes/no]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            return False
        return answer in ("yes", "y")
    return _confirmation_fn


def _make_cli_progress_fn() -> "Callable[[int, int, str, str], None]":
    """
    Return a progress callback for use in AgentRequest.metadata.

    Prints one line per step showing the step number, description, and
    current status (running / done / failed).  Uses ANSI colour helpers
    defined in the module scope.
    """
    def _progress_fn(step_num: int, total: int, description: str, status: str) -> None:
        if status == "running":
            print(f"  {cyan(chr(9203))} Step {step_num}/{total}  {bold(description[:70])}\u2026")
        elif status == "done":
            print(f"  {green(chr(10003))} Step {step_num}/{total}  {description[:70]}")
        elif status == "failed":
            print(f"  {red(chr(10007))} Step {step_num}/{total}  {description[:70]}")
    return _progress_fn


def _dispatch_via_agent_controller(
    runtime: ORBITRuntime,
    text: str,
    *,
    source: str = "cli",
    voice: bool = False,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Phase 26I: Route CLI/REPL/demo/voice commands through AgentController."""
    from core.agent_controller import AgentRequest as _AgentRequest
    _ac_req = _AgentRequest(
        text=text,
        voice=voice,
        source=source,
        metadata=dict(metadata) if metadata else {},
    )
    _ac_resp = runtime.agent_controller.handle(_ac_req, runtime=runtime)
    if _ac_resp._full_engine_result:
        return _ac_resp._full_engine_result
    return {
        "status": "success" if _ac_resp.success else "error",
        "message": _ac_resp.response,
        "steps_passed": _ac_resp.execution_summary.get("steps_passed", 0),
        "steps_failed": _ac_resp.execution_summary.get("steps_failed", 0),
        "steps_skipped": _ac_resp.execution_summary.get("steps_skipped", 0),
        "elapsed_s": _ac_resp.execution_summary.get("elapsed_s", 0.0),
        "parse_ms": 0,
    }


def _run_interactive(debug: bool = False) -> None:
    _print_banner()

    runtime = ORBITRuntime(debug=debug)

    # Voice engine — lazily initialised when user types 'voice on'
    _voice: Optional[VoiceEngine] = None

    # Vision system — lazily initialised on first vision command
    _vision_sys = None

    if debug:
        print(yellow("  [DEBUG MODE ON]\n"))

    while True:
        # FIX 5: drain background voice print queue before blocking on input()
        if _voice is not None:
            _voice.drain_print_queue()
            # FIX 5: thread watchdog check (silent unless threads are dead)
            if _voice.is_running:
                health = _voice.check_thread_health()
                if not health["all_healthy"]:
                    print(red(f"  [WATCHDOG] Dead voice threads: {health['dead_threads']}"))
                    print(yellow("  [WATCHDOG] Type 'voice off' then 'voice on' to restart."))

        try:
            raw = input(bold(cyan("  NEMO")) + " › ").strip()
        except (KeyboardInterrupt, EOFError):
            print(f"\n{dim('  Shutting down NEMO…')}")
            if _voice is not None:
                _voice.stop()
            if getattr(runtime, "conversation_manager", None) is not None:
                try:
                    runtime.conversation_manager.reset_session()
                except Exception:
                    pass
            runtime.shutdown()
            break

        if not raw:
            continue

        lower = raw.lower()

        # ── Phase 15: NEMO production commands ────────────────────────────
        if lower == "nemo_version":
            if _PRODUCTION_AVAILABLE:
                try:
                    vi = _get_version_info()
                    print()
                    print(vi.format_table())
                    print()
                except Exception as exc:
                    print(red(f"  [NEMO VERSION] Error: {exc}\n"))
            else:
                print(yellow("  [NEMO VERSION] Production subsystem not available.\n"))
            continue

        # ── Phase 21A/21B: Presence mode-switch and status commands ───────────
        if lower in ("presence status", "nemo status", "presence mode", "what mode"):
            if runtime.presence is not None:
                try:
                    s = runtime.presence.status()
                    act_type  = s.get("activity_type", "UNKNOWN")
                    act_conf  = s.get("activity_confidence", 0.0)
                    act_dur   = s.get("activity_duration_s", 0.0)
                    act_stab  = s.get("activity_stability", 0.0)
                    mode_str  = s.get("mode", "?")
                    # Format duration
                    if act_dur >= 60:
                        dur_str = f"{int(act_dur//60)}m {int(act_dur%60)}s"
                    else:
                        dur_str = f"{int(act_dur)}s"
                    print()
                    print(cyan("  ┌─ NEMO Presence ─────────────────────────────────"))
                    print(cyan(f"  │  Mode       : ") + bold(mode_str))
                    print(cyan(f"  │  Observation: {s.get('observation', '?')}"))
                    print(cyan(f"  │  Application: {s.get('application', '(none)')}"))
                    print(cyan(f"  │  Activity   : ") + bold(act_type))
                    print(cyan(f"  │  Confidence : {act_conf:.0%}"))
                    print(cyan(f"  │  Duration   : {dur_str}"))
                    print(cyan(f"  │  User state : {s.get('user_activity', '?')}"))
                    print(cyan(f"  │  Privacy    : {s.get('privacy', '?')}"))
                    print(cyan(f"  │  Idle       : {s.get('idle_s', 0):.0f}s"))
                    print(cyan("  └─────────────────────────────────────────────────"))
                    print()
                except Exception as exc:
                    print(red(f"  [PRESENCE] Error: {exc}\n"))
            else:
                print(yellow("  [PRESENCE] Presence subsystem not available.\n"))
            continue

        # Presence mode switching (detected by intent router or direct command)
        _presence_intent = None
        try:
            _tmp_intent = runtime.router.classify(raw)
            if _tmp_intent.intent == "presence.mode_switch":
                _presence_intent = _tmp_intent
        except Exception:
            pass

        if _presence_intent is not None and runtime.presence is not None:
            try:
                from core.presence.models import detect_mode_from_command, PresenceMode as _PM
                target_mode = detect_mode_from_command(raw)
                if target_mode is None:
                    target_mode = _PM.SIMPLE  # default fallback
                evt = runtime.presence.set_mode(target_mode)
                print()
                print(green(f"  [PRESENCE] Mode switched to: {target_mode}"))
                if target_mode == _PM.OFF:
                    print(dim("  [PRESENCE] Observation disabled."))
                elif target_mode == _PM.SIMPLE:
                    print(dim("  [PRESENCE] Lightweight local observation active."))
                elif target_mode == _PM.LIVE:
                    print(dim("  [PRESENCE] Live observation infrastructure ready."))
                elif target_mode == _PM.HYPER:
                    print(dim("  [PRESENCE] Hyper observation infrastructure ready."))
                print()
            except Exception as exc:
                print(red(f"  [PRESENCE] Mode switch failed: {exc}\n"))
            continue

        if lower in ("nemo_status", "nemo_health"):
            if _PRODUCTION_AVAILABLE:
                try:
                    health = _run_startup_diagnostics(runtime)
                    runtime._system_health = health
                    print()
                    print(health.format_table())
                    print()
                except Exception as exc:
                    print(red(f"  [NEMO STATUS] Error: {exc}\n"))
            else:
                print(yellow("  [NEMO STATUS] Production subsystem not available.\n"))
            continue

        if lower == "nemo_diagnostics":
            if _PRODUCTION_AVAILABLE:
                try:
                    health = _run_startup_diagnostics(runtime)
                    runtime._system_health = health
                    print()
                    print(health.to_json(indent=2))
                    print()
                except Exception as exc:
                    print(red(f"  [NEMO DIAGNOSTICS] Error: {exc}\n"))
            else:
                print(yellow("  [NEMO DIAGNOSTICS] Production subsystem not available.\n"))
            continue

        if lower == "nemo_config":
            if _PRODUCTION_AVAILABLE:
                try:
                    import json as _json
                    from core.production.config_schema import validate_config as _validate_cfg
                    from core.production.paths import get_config_path as _get_cfg_path
                    cfg_path = _get_cfg_path()
                    if cfg_path.exists():
                        raw_cfg = _json.loads(cfg_path.read_text(encoding="utf-8"))
                        result  = _validate_cfg(raw_cfg)
                        print()
                        print(result.format_report())
                        print()
                    else:
                        print(yellow("  config.json not found.\n"))
                except Exception as exc:
                    print(red(f"  [NEMO CONFIG] Error: {exc}\n"))
            else:
                print(yellow("  [NEMO CONFIG] Production subsystem not available.\n"))
            continue

        if lower == "nemo_doctor" or lower == "nemo_doctor --save":
            _save_report = (lower == "nemo_doctor --save")
            if _PRODUCTION_AVAILABLE:
                try:
                    from core.production.doctor import run_doctor as _run_doctor, save_doctor_report as _save_doctor
                    _, report_text = _run_doctor(runtime=runtime)
                    print()
                    print(report_text)
                    print()
                    if _save_report:
                        saved = _save_doctor(report_text)
                        if saved:
                            print(green(f"  Report saved to: {saved}\n"))
                        else:
                            print(red("  Failed to save report. Check logs.\n"))
                except Exception as exc:
                    print(red(f"  [NEMO DOCTOR] Error: {exc}\n"))
            else:
                print(yellow("  [NEMO DOCTOR] Production subsystem not available.\n"))
            continue

        if lower == "nemo_reset_config":
            if _PRODUCTION_AVAILABLE:
                print(yellow("  This will restore config.json to defaults."))
                try:
                    answer = input("  Confirm reset? [yes/no]: ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    answer = "no"
                if answer == "yes":
                    from core.production.paths import get_config_path as _gcp, get_project_root as _gpr
                    from core.production.backup import backup_config as _bkup
                    _bkup()  # backup first
                    default_cfg = _gpr() / "config.json.default"
                    cfg = _gcp()
                    if default_cfg.exists():
                        import shutil
                        shutil.copy2(default_cfg, cfg)
                        print(green("  Config reset from config.json.default.\n"))
                    else:
                        print(yellow("  config.json.default not found. Config unchanged.\n"))
                else:
                    print(dim("  Reset cancelled.\n"))
            else:
                print(yellow("  [NEMO RESET CONFIG] Production subsystem not available.\n"))
            continue

        if lower == "nemo_reset_cache":
            if _PRODUCTION_AVAILABLE:
                print(yellow("  This will clear the cache/ directory."))
                try:
                    answer = input("  Confirm reset? [yes/no]: ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    answer = "no"
                if answer == "yes":
                    from core.production.paths import get_cache_dir as _gcd
                    import shutil
                    cache_d = _gcd()
                    if cache_d.exists():
                        shutil.rmtree(cache_d, ignore_errors=True)
                        cache_d.mkdir(exist_ok=True)
                        print(green("  Cache cleared.\n"))
                    else:
                        print(yellow("  cache/ directory does not exist.\n"))
                else:
                    print(dim("  Reset cancelled.\n"))
            else:
                print(yellow("  [NEMO RESET CACHE] Production subsystem not available.\n"))
            continue

        if lower == "nemo_reset_learning":
            if _PRODUCTION_AVAILABLE:
                print(red("  WARNING: This will permanently delete all learned user data."))
                print(yellow("  Type exactly 'yes' to confirm. Anything else cancels."))
                try:
                    answer = input("  Confirm reset? [yes/no]: ").strip()
                except (KeyboardInterrupt, EOFError):
                    answer = "no"
                if answer == "yes":
                    from core.production.paths import get_data_dir as _gdd
                    from core.production.backup import backup_user_intelligence as _bkup_ui
                    import shutil
                    _bkup_ui()  # backup before delete
                    ui_dir = _gdd() / "user_intelligence"
                    if ui_dir.exists():
                        shutil.rmtree(ui_dir, ignore_errors=True)
                        ui_dir.mkdir(exist_ok=True)
                        print(green("  User intelligence data cleared. Backup created.\n"))
                    else:
                        print(yellow("  No user intelligence data to clear.\n"))
                else:
                    print(dim("  Reset cancelled.\n"))
            else:
                print(yellow("  [NEMO RESET LEARNING] Production subsystem not available.\n"))
            continue

        if lower == "nemo_reset_state":
            if _PRODUCTION_AVAILABLE:
                print(yellow("  This will clear session state (data/session.json)."))
                try:
                    answer = input("  Confirm reset? [yes/no]: ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    answer = "no"
                if answer == "yes":
                    from core.production.paths import get_data_dir as _gdd2
                    session_file = _gdd2() / "session.json"
                    if session_file.exists():
                        session_file.unlink()
                        print(green("  Session state cleared.\n"))
                    else:
                        print(yellow("  No session state to clear.\n"))
                else:
                    print(dim("  Reset cancelled.\n"))
            else:
                print(yellow("  [NEMO RESET STATE] Production subsystem not available.\n"))
            continue

        # ── Meta commands ──────────────────────────────────────────────────
        if lower in ("quit", "exit", "q"):
            print(dim("\n  Closing browser and shutting down NEMO. Goodbye!\n"))
            if _voice is not None:
                _voice.stop()
            runtime.shutdown()
            break

        # ── Voice commands ─────────────────────────────────────────────────
        if lower == "voice on":
            if _voice is not None and _voice.is_running:
                print(yellow("\n  [VOICE] Already running. Type 'voice status' for details.\n"))
            else:
                print(dim("\n  [VOICE] Starting voice engine…"))
                # Phase 21E-C: Use VoiceAdapter as the runtime so voice
                # commands are routed through ConversationManager.
                _ve_runtime = runtime
                if getattr(runtime, "voice_adapter", None) is not None:
                    _ve_runtime = runtime.voice_adapter
                _voice = VoiceEngine(runtime=_ve_runtime)
                # Attach VoiceEngine to VoiceAdapter for response delivery
                if getattr(runtime, "voice_adapter", None) is not None:
                    runtime.voice_adapter.attach_voice_engine(_voice)
                ok = _voice.start()
                if ok:
                    print(green("  [VOICE] Voice engine started. Say 'hey orbit' to activate.\n"))
                else:
                    print(red("  [VOICE] Failed to start voice engine. Check logs above.\n"))
            continue

        if lower == "voice off":
            if _voice is None or not _voice.is_running:
                print(yellow("\n  [VOICE] Voice engine is not running.\n"))
            else:
                _voice.stop()
                print(green("  [VOICE] Voice engine stopped.\n"))
            continue

        if lower == "voice status":
            _print_voice_status(_voice)
            continue

        if lower == "voices":
            _print_voices(_voice)
            continue

        if lower.startswith("set voice "):
            vname = raw[10:].strip()
            if not vname:
                print(yellow("\n  Usage: set voice <name>  (e.g. set voice zira)\n"))
            elif _voice is None:
                # Apply to settings without a running engine
                try:
                    from core.voice_engine import _Pyttsx3TTS, _SETTINGS
                    import json
                    voices = _Pyttsx3TTS.enumerate_voices()
                    match  = next(
                        (v for v in voices if vname.lower() in v["name"].lower()),
                        None,
                    )
                    if match:
                        _SETTINGS.parent.mkdir(parents=True, exist_ok=True)
                        data = json.loads(_SETTINGS.read_text()) if _SETTINGS.exists() else {}
                        data.setdefault("tts", {}).setdefault("offline", {})["voice_id"] = match["id"]
                        _SETTINGS.write_text(json.dumps(data, indent=2))
                        print(green(f"  [VOICE] Voice set to {match['name']!r} — will apply on 'voice on'.\n"))
                    else:
                        print(yellow(f"  [VOICE] Voice {vname!r} not found. Type 'voices' to list.\n"))
                except Exception as exc:
                    print(red(f"  [VOICE] Error: {exc}\n"))
            else:
                ok, msg = _voice.set_voice(vname)
                icon = green("✔") if ok else red("✘")
                print(f"\n  {icon}  {msg}\n")
            continue

        if lower == "voice mode offline":
            if _voice is None:
                print(yellow("\n  [VOICE] Start voice engine first ('voice on').\n"))
            else:
                _voice.set_voice_mode("offline")
                print(green("  [VOICE] Switched to offline (pyttsx3) TTS.\n"))
            continue

        if lower == "voice mode neural":
            if _voice is None:
                print(yellow("\n  [VOICE] Start voice engine first ('voice on').\n"))
            else:
                _voice.set_voice_mode("neural")
                print(green("  [VOICE] Switched to neural (edge-tts) TTS.\n"))
            continue

        if lower == "listen":
            if _voice is None:
                print(yellow("\n  [VOICE] Start voice engine first ('voice on').\n"))
            else:
                print(dim("\n  [VOICE] One-shot listen — speak now…"))
                text = _voice.listen_once(timeout=8.0)
                if text:
                    print(cyan(f"  [VOICE] Heard: {text!r}  — executing…\n"))
                    workflow = runtime.parser.parse(text)
                    _print_workflow_preview(workflow)
                    result = _dispatch_via_agent_controller(
                        runtime,
                        text,
                        source="voice",
                        voice=True,
                        metadata={
                            "confirmation_fn": _make_cli_confirmation_fn(),
                            "progress_fn": _make_cli_progress_fn(),
                        },
                    )
                    _print_result(result)
                else:
                    print(yellow("  [VOICE] Nothing heard. Try again.\n"))
            continue

        if lower == "stop listening":
            if _voice is not None:
                _voice.interrupt()
                print(yellow("  [VOICE] Listening interrupted.\n"))
            continue

        # ── speak <text>  — SYSTEM COMMAND, bypasses NLP/planner ──────────
        if lower.startswith("speak "):
            speech_text = raw[6:].strip()
            if not speech_text:
                print(yellow("\n  Usage: speak <text>"))
                print(dim("  Example: speak hello from orbit\n"))
            else:
                _speak_direct(speech_text, _voice)
                print()
            continue

        # bare 'speak' with no argument → usage hint
        if lower == "speak":
            print(yellow("\n  Usage: speak <text>"))
            print(dim("  Example: speak hello from orbit\n"))
            continue

        # ── VISION commands — bypass NLP, route directly to VisionSystem ────
        # Lazy singleton: created on first vision command, reused after.
        def _get_vision():
            nonlocal _vision_sys
            if _vision_sys is None:
                try:
                    from modules.vision import VisionSystem
                    _vision_sys = VisionSystem()
                except ImportError as _ie:
                    print(red(f"\n  [VISION] Missing dependency: {_ie}"))
                    print(yellow("  Install vision deps: pip install mss Pillow easyocr pygetwindow opencv-python\n"))
            return _vision_sys

        if lower in ("screenshot", "capture screen", "take screenshot"):
            vs = _get_vision()
            if vs:
                try:
                    _, path = vs.capture_screen()
                    print(cyan(f"\n  [VISION] Screenshot saved → {path}\n"))
                except Exception as e:
                    print(red(f"\n  [VISION] Screenshot failed: {e}\n"))
            continue

        if lower in ("what is on screen", "what's on screen",
                     "summarize screen", "describe screen",
                     "describe what you see", "what do you see",
                     "what can you see"):
            vs = _get_vision()
            if vs:
                try:
                    result = vs.summarize_screen()
                    print(cyan(f"\n  [VISION] Screen type: {result['content_type']}"))
                    print(bold(f"  {result['summary']}"))
                    if result.get("visible_text"):
                        print(dim("\n  Visible text (top matches):"))
                        for t in result["visible_text"][:8]:
                            print(dim(f"    · {t}"))
                    print()
                except Exception as e:
                    print(red(f"\n  [VISION] Summarize failed: {e}\n"))
            continue

        if lower in ("read screen", "read the screen", "read this error",
                     "extract text", "ocr screen"):
            vs = _get_vision()
            if vs:
                try:
                    regions = vs.extract_text()
                    print(cyan(f"\n  [VISION] OCR detected {len(regions)} text regions:"))
                    for r in regions[:20]:
                        bar = "█" * int(r.confidence * 10)
                        print(f"    [{bar:<10}] {r.confidence:.0%}  {r.text!r}")
                    print()
                except Exception as e:
                    print(red(f"\n  [VISION] OCR failed: {e}\n"))
            continue

        if lower in ("list windows", "list open windows",
                     "what windows are open", "show windows"):
            vs = _get_vision()
            if vs:
                try:
                    windows = vs.list_windows()
                    if not windows:
                        print(yellow("\n  [VISION] No visible windows found.\n"))
                    else:
                        print(cyan(f"\n  [VISION] {len(windows)} window(s) open:"))
                        for w in windows:
                            flag = bold(" ← ACTIVE") if w.is_active else ""
                            print(f"    · {w.title!r}  ({w.width}×{w.height}){flag}")
                        print()
                except Exception as e:
                    print(red(f"\n  [VISION] Window list failed: {e}\n"))
            continue

        if lower.startswith("find text "):
            query = raw[10:].strip()
            vs = _get_vision()
            if vs and query:
                try:
                    matches = vs.find_text_on_screen(query)
                    if not matches:
                        print(yellow(f"\n  [VISION] Text {query!r} not found on screen.\n"))
                    else:
                        print(cyan(f"\n  [VISION] Found {len(matches)} match(es) for {query!r}:"))
                        for m in matches[:5]:
                            print(f"    · {m.text!r}  conf={m.confidence:.0%}  center={m.center}")
                        print()
                except Exception as e:
                    print(red(f"\n  [VISION] Find text failed: {e}\n"))
            elif not query:
                print(yellow("\n  Usage: find text <query>\n"))
            continue

        if lower.startswith("click text "):
            query = raw[11:].strip()
            vs = _get_vision()
            if vs and query:
                try:
                    result = vs.click_text(query)
                    status = result.get("status", "?")
                    msg    = result.get("message", "")
                    if status == "success":
                        coords = result.get("coordinates", [])
                        print(cyan(f"\n  [VISION] Clicked {query!r} at {coords}\n"))
                    else:
                        print(yellow(f"\n  [VISION] Click {status}: {msg}\n"))
                except Exception as e:
                    print(red(f"\n  [VISION] Click failed: {e}\n"))
            elif not query:
                print(yellow("\n  Usage: click text <label>\n"))
            continue

        # ── vision debug [<query>] ─────────────────────────────────────────
        if lower == "vision debug" or lower.startswith("vision debug "):
            dbq = raw[12:].strip() if lower.startswith("vision debug ") else None
            vs  = _get_vision()
            if vs:
                try:
                    result = vs.debug_screen(query=dbq)
                    if result["status"] == "success":
                        print(cyan(f"\n  [VISION] Debug screenshot saved:"))
                        print(bold(f"  {result['debug_image']}"))
                        print(dim(f"  {result['ocr_regions']} regions annotated"
                                  + (f", {result['matches']} match(es) for {dbq!r}"
                                     if dbq else "") + "\n"))
                    else:
                        print(red(f"\n  [VISION] Debug failed: {result.get('message')}\n"))
                except Exception as e:
                    print(red(f"\n  [VISION] Debug failed: {e}\n"))
            continue

        # ── context_debug <command> — routing inspector ────────────────────────
        if lower == "context_debug" or lower.startswith("context_debug "):
            dbg_cmd = raw[len("context_debug"):].strip()
            if not dbg_cmd:
                print(yellow("\n  Usage: context_debug <command>"))
                print(dim("  Example: context_debug what project am i working on\n"))
            else:
                _run_context_routing_debug(runtime, dbg_cmd)
            continue

        # ── Situational Awareness commands ────────────────────────────────
        if lower in (
            "what am i doing", "what are you doing", "what am i up to",
            "what's on", "situation", "awareness",
            "current activity", "what is happening", "what's happening",
        ):
            # OrbitContextEngine produces a richer headline (planner-aware, OS-level)
            try:
                report = runtime.context_engine.summarize_context()
                print()
                print(bold(cyan("  ┌─ NEMO Context Engine ──────────────────────────────────")))
                print(bold(f"  │  {report.headline}"))
                print(dim(  "  └────────────────────────────────────────────────────────────"))
            except Exception:
                pass
            _print_awareness(runtime.awareness)
            continue

        if lower in (
            "what am i working on", "what project am i on",
            "what project am i working on", "which project", "what project",
            "active project", "current project", "detect project",
        ):
            try:
                _print_context_project(runtime.context_engine)
            except Exception as exc:
                print(red(f"\n  [CONTEXT ENGINE] Project detection error: {exc}\n"))
            continue

        if lower in (
            "summarize my current context", "summarize context",
            "context summary", "what is my context", "full context",
            "describe my context",
        ):
            # OrbitContextEngine.summarize_context() produces the full picture
            try:
                report = runtime.context_engine.summarize_context()
                print()
                print(bold(cyan("  ┌─ NEMO Context Engine — Full Summary ──────────────────")))
                print(bold(f"  │  {report.headline}"))
                print(dim(  "  └────────────────────────────────────────────────────────────"))
            except Exception as exc:
                print(red(f"\n  [CONTEXT ENGINE] Summarize failed: {exc}\n"))
            _print_awareness(runtime.awareness)
            continue

        if lower in ("where am i", "current context", "current state"):
            _print_awareness(runtime.awareness)
            continue

        if lower in (
            "recent actions", "recent commands", "last actions",
            "what have i been doing", "what have i done",
            "what did i do", "show history", "show recent", "command history",
        ):
            # Use OrbitContextEngine which merges runtime history + routine log
            actions = runtime.context_engine.get_recent_actions(10)
            print()
            print(bold("  Recent Actions"))
            print(dim("  " + "─" * 50))
            if actions:
                for a in actions:
                    col = green if a.status == "success" else (
                          yellow if a.status == "partial" else red)
                    print(f"    {col(f'[{a.status[:1].upper()}]')}  {a.command[:60]}")
            else:
                print(dim("  No recent actions yet."))
            print()
            continue

        if lower in (
            "next steps", "what should i do", "what next",
            "what should i do next", "what to do next",
            "recommendations", "suggest actions", "suggest next",
            "what can i do",
        ):
            # OrbitContextEngine includes planner-state-aware suggestions
            hints = runtime.context_engine.suggest_next_actions()
            print()
            if hints:
                print(cyan("  ✦ Suggested next steps:\n"))
                for i, h in enumerate(hints, 1):
                    print(f"    {dim(str(i)+'.'+''):5} {h}")
            else:
                print(yellow("  No suggestions yet — run more commands to build history."))
            print()
            continue

        if lower in ("continue my work", "continue", "resume", "resume work",
                     "pick up where i left off"):
            print()
            print(cyan("  [CONTEXT ENGINE] Building context-enriched plan…"))
            # OrbitContextEngine.build_planner_context() merges everything
            ctx_dict = runtime.context_engine.build_planner_context()
            goal     = "continue my work"
            # Inject active project as goal hint if available
            if ctx_dict.get("active_project"):
                proj = ctx_dict["active_project"]
                file = ctx_dict.get("active_file", "")
                if file:
                    goal = f"continue working on {file} in {proj}"
                else:
                    goal = f"continue working on {proj}"
            # Display awareness summary first (headline from OrbitContextEngine)
            try:
                report = runtime.context_engine.summarize_context()
                print()
                print(bold(cyan("  ┌─ NEMO Context Engine ──────────────────────────────────")))
                print(bold(f"  │  {report.headline}"))
                print(dim(  "  └────────────────────────────────────────────────────────────"))
            except Exception:
                pass
            _print_awareness(runtime.awareness)
            # Feed enriched context to TaskPlanner
            _run_task_planner(runtime.task_planner, goal, runtime.context)
            continue


        if lower == "help":
            print(_HELP_TEXT)
            continue

        if lower == "history":
            _print_history(runtime.history)
            continue

        if lower == "context":
            _print_context(runtime.context)
            continue

        if lower == "context clear":
            runtime.context.clear_context()
            print(yellow("\n  [*] Session context cleared.\n"))
            continue

        if lower == "tools":
            _print_tools(runtime.registry)
            continue

        if lower.startswith("tool "):
            _print_tool_detail(runtime.registry, raw[5:].strip())
            continue

        if lower.startswith("search tools "):
            _print_tool_search(runtime.registry, raw[13:].strip())
            continue

        if lower.startswith("plan "):
            goal = raw[5:].strip()
            _print_plan_debug(runtime.planner, runtime.context, goal,
                              task_planner=runtime.task_planner)
            continue

        # ── TaskPlanner dry-run ────────────────────────────────────────────
        if lower.startswith("tplan "):
            goal = raw[6:].strip()
            _print_task_plan_debug(runtime.task_planner, goal, runtime.context)
            continue

        # ── TaskPlanner autonomous execution ──────────────────────────────
        if lower.startswith("execute "):
            goal = raw[8:].strip()
            if not goal:
                print(yellow("\n  Usage: execute <goal>\n"))
            else:
                _run_task_planner(runtime.task_planner, goal, runtime.context)
            continue

        # ── TaskPlanner plan history ───────────────────────────────────────
        if lower == "plans":
            _print_plans(runtime.task_planner)
            continue

        if lower == "list apps" or lower.startswith("list apps "):
            parts   = lower.split(maxsplit=2)
            tf      = parts[2] if len(parts) > 2 else None
            _print_apps(runtime.discovery, type_filter=tf)
            continue

        if lower == "refresh apps":
            print()
            runtime.discovery.refresh_registry()
            s = runtime.discovery.stats()
            print(cyan(f"  [APPS] Registry refreshed — {s['total']} apps total"))
            for t, n in sorted(s['by_type'].items()):
                print(dim(f"    {t:<6} {n} apps"))
            print()
            continue

        if lower.startswith("find app "):
            query = raw[9:].strip()
            _print_app_search(runtime.discovery, query)
            continue

        # ── Context Engine diagnostic ──────────────────────────────────────────
        if lower == "context_test":
            _run_context_engine_diagnostics(runtime.context_engine)
            continue

        if lower == "debug":
            runtime.debug          = not runtime.debug
            runtime.parser.verbose = runtime.debug
            runtime.engine.verbose = runtime.debug
            state = "ON" if runtime.debug else "OFF"
            print(yellow(f"\n  [*] Debug mode {state}\n"))
            continue

        if lower == "demo":
            print(bold(f"\n  Running {len(_DEMO_COMMANDS)} demo command(s)...\n"))
            for cmd in _DEMO_COMMANDS:
                print(bold(f"  > {cmd}"))
                workflow = runtime.parser.parse(cmd)
                _print_workflow_preview(workflow)
                result = _dispatch_via_agent_controller(
                    runtime,
                    cmd,
                    source="demo",
                    metadata={
                        "confirmation_fn": _make_cli_confirmation_fn(),
                        "progress_fn": _make_cli_progress_fn(),
                    },
                )
                _print_result(result)
                time.sleep(0.5)
            continue

        # ── Memory commands ────────────────────────────────────────────────
        if lower == "memories":
            _print_memories(runtime.memory)
            continue

        if lower.startswith("remember "):
            # Pass the FULL raw text including "remember" so that NLP patterns
            # like "remember vscode is my editor" match correctly.
            result = runtime.memory.extract_and_store(raw)
            if result is None:
                print(yellow(f"\n  Could not parse memory pattern — try:\n"
                             f"  'remember that my X is Y'  or  'my X is Y'\n"
                             f"  'remember vscode is my editor'\n"))
            else:
                _, msg = result
                print(f"\n  {green('✔') if 'Stored' in msg else red('✘')}  {msg}\n")
            continue


        if lower.startswith("forget "):
            key = raw[7:].strip()
            found, msg = runtime.memory.forget(key)
            icon = green("✔") if found else yellow("~")
            print(f"\n  {icon}  {msg}\n")
            continue

        # ── Routine commands ───────────────────────────────────────────────
        if lower == "routines":
            _print_routines(runtime.routine)
            continue

        if lower == "suggest" or lower == "suggestions":
            hints = runtime.routine.suggest_routines()
            if hints:
                print(cyan("\n  ✦ Proactive suggestions:\n"))
                for i, h in enumerate(hints, 1):
                    print(f"    {dim(str(i))}  {h}")
                print()
            else:
                print(yellow("\n  No suggestions yet — run more commands to build history.\n"))
            continue

        if lower.startswith("create routine "):
            rname = raw[15:].strip()
            if not rname:
                print(yellow("\n  Usage: create routine <name>\n"))
            else:
                msg = runtime.routine.start_recording(rname)
                rec_icon = "🔴" if _ANSI else "[REC]"
                print(f"\n  {rec_icon}  {cyan(msg)}\n")
            continue

        if lower == "stop recording":
            ok, msg = runtime.routine.stop_recording()
            icon = green("✔") if ok else red("✘")
            print(f"\n  {icon}  {msg}\n")
            continue

        if lower.startswith("delete routine "):
            rname = raw[15:].strip()
            ok, msg = runtime.routine.delete_routine(rname)
            icon = green("✔") if ok else yellow("~")
            print(f"\n  {icon}  {msg}\n")
            continue

        # ── run <routine-name>  (must come BEFORE the NL fallback) ─────────
        # Only intercept if the token after "run" is a known routine name.
        if lower.startswith("run "):
            candidate = _normalise_routine_name(raw[4:].strip())
            known = {r.name for r in runtime.routine.list_routines()}
            if candidate in known:
                print(cyan(f"\n  ▶  Running routine '{candidate}'…\n"))
                r = runtime.routine.run_routine(candidate, runtime.engine)
                _print_result(r)
                continue
            # else fall through to NLP handler below

        # ── LLM provider commands ──────────────────────────────────────────
        if lower.startswith("set llm "):
            provider_name = raw[8:].strip().lower()
            valid = ("gemini", "ollama", "openai", "claude", "nvidia")
            if not provider_name:
                print(yellow("\n  Usage: set llm <provider>"))
                print(dim(f"  Providers: {', '.join(valid)}\n"))
            elif provider_name not in valid:
                print(red(f"\n  [LLM] Unknown provider: {provider_name!r}"))
                print(dim(f"  Available: {', '.join(valid)}\n"))
            else:
                print(dim(f"\n  [LLM] Switching to {provider_name!r}…"))
                ok = runtime.llm.set_provider(provider_name)
                if ok:
                    if runtime.llm.is_available():
                        print(green(f"  [LLM] ✔  {provider_name} is ready"
                                    f"  (model: {runtime.llm.model})\n"))
                    else:
                        st = runtime.llm.get_status()
                        reason = st.get("unavailable_reason", "")
                        print(yellow(f"  [LLM] ⚠  {provider_name} is not available."))
                        if reason:
                            print(yellow(f"     → {reason}"))
                        print()
                else:
                    print(red(f"  [LLM] Could not switch to {provider_name!r}.\n"))
            continue

        if lower == "llm_status":
            _print_llm_status(runtime.llm)
            continue

        if lower == "llm_ping":
            _llm_ping(runtime.llm)
            continue

        # ── NVIDIA NIM diagnostics ────────────────────────────────────────────
        if lower == "nvidia_status":
            _print_nvidia_status(runtime.llm)
            continue

        if lower == "nvidia_models":
            _print_nvidia_models()
            continue

        if lower.startswith("nvidia_model "):
            new_model = raw[13:].strip()
            if not new_model:
                print(yellow("\n  Usage: nvidia_model <model_id>\n"))
            else:
                _set_nvidia_model(runtime.llm, new_model)
            continue

        # ── Model Registry diagnostics ────────────────────────────────────────
        if lower == "models":
            _print_model_registry()
            continue

        if lower.startswith("model_info "):
            parts = raw[11:].strip().split(None, 1)
            if len(parts) < 2:
                print(yellow("\n  Usage: model_info <provider> <model_id>\n"))
            else:
                _print_model_info(parts[0].lower(), parts[1].strip())
            continue

        # ── Phase 8B: Model Routing commands ─────────────────────────────────
        if lower in ("model_routing manual", "model_routing auto"):
            mode = lower.split()[-1]
            ok = runtime.llm.set_routing_mode(mode)
            if ok:
                print(green(f"\n  ✓ Model routing mode set to {mode.upper()}.\n"))
            else:
                print(yellow(f"\n  Unknown routing mode: {mode!r}. Use 'manual' or 'auto'.\n"))
            continue

        if lower == "model_routing_status":
            _print_model_routing_status(runtime.llm)
            continue

        if lower.startswith("route_model "):
            parts = raw[12:].strip().split()
            explain = "--explain" in parts
            profile_name = next((p for p in parts if not p.startswith("--")), None)
            if not profile_name:
                print(yellow("\n  Usage: route_model <profile> [--explain]\n"))
                print(yellow("  Profiles: general, coding, reasoning, planning, long_context,"))
                print(yellow("            tool_use, summarization, vision, document_understanding, offline\n"))
            else:
                _route_model_command(runtime.llm, profile_name, explain=explain)
            continue

        if lower == "model_performance":
            _print_model_performance(runtime.llm)
            continue

        if lower.startswith("model_performance "):
            parts = raw[18:].strip().split(None, 1)
            if len(parts) < 2:
                print(yellow("\n  Usage: model_performance <provider> <model_id>\n"))
            else:
                _print_model_performance(runtime.llm, provider=parts[0], model_id=parts[1])
            continue

        if lower.startswith("llm_ask "):
            prompt = raw[8:].strip()
            if not prompt:
                print(yellow("\n  Usage: llm_ask <prompt>\n"))
            else:
                _llm_ask(runtime.llm, prompt)
            continue

        if lower.startswith("llm_debug "):
            prompt = raw[10:].strip()
            if not prompt:
                print(yellow("\n  Usage: llm_debug <prompt>\n"))
            else:
                _llm_debug(runtime.llm, prompt)
            continue

        if lower.startswith("intent_debug "):
            text = raw[13:].strip()
            if not text:
                print(yellow("\n  Usage: intent_debug <text>\n"))
            else:
                _print_intent_debug(runtime.router, text)
            continue

        if lower == "intent_history":
            _print_intent_history(runtime)
            continue

        if lower.startswith("decision_debug "):
            text = raw[15:].strip()
            if not text:
                print(yellow("\n  Usage: decision_debug <text>\n"))
            else:
                _print_decision_debug(runtime.router, runtime.decision_router, text)
            continue

        if lower.startswith("plan_debug "):
            goal_text = raw[11:].strip()
            if not goal_text:
                print(yellow("\n  Usage: plan_debug <goal>\n"))
            else:
                _print_plan_debug(runtime, goal_text)
            continue

        if lower == "execution_debug":
            _print_execution_debug(runtime)
            continue

        if lower == "provider_debug":
            _print_provider_debug(runtime)
            continue

        if lower == "provider_benchmark":
            _run_provider_benchmark(runtime)
            continue

        if lower == "agent_status":
            _print_agent_status(runtime)
            continue

        if lower == "agent_metrics":
            _print_agent_metrics(runtime)
            continue

        # ---- Agent Mode commands -----
        if lower == "agent_mode on":
            runtime.agent_loop.enable()
            print(f"\n  {green(chr(10003))}  Agent Mode {bold('ON')}.  {dim('Multi-step goals execute iteratively.')}\n")
            continue

        if lower == "agent_mode off":
            runtime.agent_loop.disable()
            print(f"\n  {yellow('~')}  Agent Mode {bold('OFF')}.  {dim('Commands execute as single requests.')}\n")
            continue

        if lower == "agent_goal":
            _print_agent_goal(runtime)
            continue

        if lower.startswith("agent_stop"):
            parts  = lower.split(maxsplit=1)
            gid    = parts[1].strip() if len(parts) > 1 else None
            msg    = runtime.agent_loop.stop(goal_id=gid)
            print(f"\n  {yellow('~')}  {msg}\n")
            continue

        if lower.startswith("agent_resume"):
            parts  = lower.split(maxsplit=1)
            gid    = parts[1].strip() if len(parts) > 1 else None
            _loop_st = runtime.agent_loop.get_status()
            if _loop_st["status"] != "paused":
                print(f"\n  {yellow('~')}  No paused goal to resume.\n")
                continue
            _resume_ctx = ExecutionContext(
                runtime         = runtime,
                confirmation_fn = _make_cli_confirmation_fn(),
                progress_fn     = _make_cli_progress_fn(),
                metrics         = runtime.agent_controller.metrics,
            )
            _resume_result = runtime.agent_loop.resume(ctx=_resume_ctx, goal_id=gid)
            _print_result(_resume_result)
            continue

        if lower == "agent_history":
            _print_agent_loop_history(runtime)
            continue

        if lower == "agent_clear":
            runtime.agent_loop.clear_history()
            print(f"\n  {green(chr(10003))}  Goal history cleared.\n")
            continue

        # ── Skill System CLI commands ─────────────────────────────────────────

        if lower == "skills":
            _print_skills(runtime)
            continue

        if lower.startswith("skill_info "):
            _skill_arg = raw[len("skill_info "):].strip()
            _print_skill_info(runtime, _skill_arg)
            continue

        if lower == "reload_skills":
            _print_reload_skills(runtime)
            continue

        # ── Phase 9: Cognitive Strategy Engine commands ────────────────────
        if lower == "strategy_status":
            _print_strategy_status(runtime)
            continue

        if lower.startswith("strategy_explain "):
            _cse_text = raw[len("strategy_explain "):].strip()
            _print_strategy_explain(runtime, _cse_text)
            continue

        if lower == "strategy_metrics":
            _print_strategy_metrics(runtime)
            continue

        # ── Phase 10A: Knowledge Engine commands ──────────────────────────
        if lower == "knowledge_status":
            _print_knowledge_status(runtime)
            continue

        if lower == "knowledge_graph":
            _print_knowledge_graph(runtime)
            continue

        if lower == "knowledge_metrics":
            _print_knowledge_metrics(runtime)
            continue

        if lower.startswith("knowledge_explain "):
            _ke_text = raw[len("knowledge_explain "):].strip()
            _print_knowledge_explain(runtime, _ke_text)
            continue

        if lower.startswith("knowledge_package "):
            _ke_text = raw[len("knowledge_package "):].strip()
            _print_knowledge_package(runtime, _ke_text)
            continue

        # ── Phase 10B: Knowledge Acquisition Layer commands ────────────────
        if lower == "knowledge_sources":
            _print_knowledge_sources(runtime)
            continue

        if lower == "knowledge_scan":
            _print_knowledge_scan(runtime)
            continue

        if lower.startswith("knowledge_search "):
            _ke_text = raw[len("knowledge_search "):].strip()
            _print_knowledge_search(runtime, _ke_text)
            continue

        if lower == "knowledge_adapter_status":
            _print_knowledge_adapter_status(runtime)
            continue

        if lower == "knowledge_acquisition_metrics":
            _print_knowledge_acquisition_metrics(runtime)
            continue

        # ── Phase 11: Document Intelligence Engine commands ────────────────
        if lower.startswith("document_parse "):
            _print_document_parse(raw[len("document_parse "):].strip())
            continue

        if lower.startswith("document_summary "):
            _print_document_summary(raw[len("document_summary "):].strip())
            continue

        if lower.startswith("document_structure "):
            _print_document_structure(raw[len("document_structure "):].strip())
            continue

        if lower.startswith("document_chunks "):
            _print_document_chunks(raw[len("document_chunks "):].strip())
            continue

        if lower == "document_metrics":
            _print_document_metrics(runtime)
            continue

        # ── Phase 12: Reflection Engine commands ──────────────────────────────
        if lower == "reflection_status":
            _print_reflection_status(runtime)
            continue

        if lower == "reflection_metrics":
            _print_reflection_metrics(runtime)
            continue

        if lower.startswith("reflection_explain "):
            _print_reflection_explain(runtime, raw[len("reflection_explain "):].strip().strip('"'))
            continue

        if lower.startswith("reflection_validate "):
            _print_reflection_validate(runtime, raw[len("reflection_validate "):].strip().strip('"'))
            continue

        # ── Phase 13: User Intelligence commands ─────────────────────────────
        if lower == "user_status":
            _print_user_status(runtime)
            continue

        if lower == "user_profile":
            _print_user_profile(runtime)
            continue

        if lower == "user_habits":
            _print_user_habits(runtime)
            continue

        if lower == "user_preferences":
            _print_user_preferences(runtime)
            continue

        if lower == "user_workflows":
            _print_user_workflows(runtime)
            continue

        if lower == "user_predictions":
            _print_user_predictions(runtime)
            continue

        if lower == "user_recommendations":
            _print_user_recommendations(runtime)
            continue

        if lower == "user_metrics":
            _print_user_metrics(runtime)
            continue

        if lower == "user_model_signals":
            _print_user_model_signals(runtime)
            continue

        if lower == "user_reset":
            runtime.learning_engine.reset()
            print(green("\n  ✔  All User Intelligence data wiped.\n"))
            continue

        if lower == "user_export":
            import json as _json_ui
            data = runtime.learning_engine.export_data()
            print()
            print(bold("  User Intelligence Export:"))
            print("  " + _json_ui.dumps(data, indent=2, ensure_ascii=False, default=str)
                  .replace("\n", "\n  "))
            print()
            continue

        if lower.startswith("user_import "):
            import json as _json_ui
            raw_json = raw[len("user_import "):].strip()
            try:
                data = _json_ui.loads(raw_json)
                ok   = runtime.learning_engine.import_data(data)
                if ok:
                    print(green("\n  ✔  User Intelligence data imported successfully.\n"))
                else:
                    print(red("\n  ✘  Import failed: invalid data format.\n"))
            except Exception as exc:
                print(red(f"\n  ✘  Import failed: {exc}\n"))
            continue

        # Phase 23A: Route interactive CLI turns through ConversationManager (single entry point)
        # Mirrors VoiceAdapter: manages session context, intent routing, confirmation/clarification,
        # and forwards executable intents to AgentController.handle(runtime=runtime).
        print()

        # Parse preview (observational — does not affect execution)
        try:
            workflow = runtime.parser.parse(raw)
            _print_workflow_preview(workflow)
        except Exception:
            pass

        if getattr(runtime, "conversation_manager", None) is not None:
            turn_result = runtime.submit_cli_turn(raw)
            if turn_result is not None:
                if turn_result.response_text:
                    print(f"NEMO: {turn_result.response_text}")
                else:
                    print("NEMO: [Done]")
            else:
                print("NEMO: [No response received]")
            continue

        # Fallback path if ConversationManager is unavailable
        from core.agent_controller import AgentRequest as _AgentRequest
        _ac_req    = _AgentRequest(
            text     = raw,
            source   = "cli",
            metadata = {
                "confirmation_fn": _make_cli_confirmation_fn(),
                "progress_fn":     _make_cli_progress_fn(),
            },
        )
        _ac_resp   = runtime.agent_controller.handle(_ac_req, runtime=runtime)

        # Extract the full engine result dict stored by the controller
        _eng_result = _ac_resp._full_engine_result

        # If the engine wasn't called (clarification / confirmation gate),
        # synthesise a minimal result dict so _print_result() still works.
        if not _eng_result:
            if _ac_resp.needs_clarification:
                print(f"\n  {yellow('?')}  {cyan(_ac_resp.response)}\n")
                continue
            if _ac_resp.needs_confirmation:
                print(f"\n  {yellow('!')}  {cyan(_ac_resp.response)}\n")
                continue
            _eng_result = {
                "status":        "success" if _ac_resp.success else "error",
                "message":       _ac_resp.response,
                "steps_passed":  _ac_resp.execution_summary.get("steps_passed", 0),
                "steps_failed":  _ac_resp.execution_summary.get("steps_failed", 0),
                "steps_skipped": _ac_resp.execution_summary.get("steps_skipped", 0),
                "elapsed_s":     0.0,
                "parse_ms":      0,
            }

        _print_result(_eng_result)


# ══════════════════════════════════════════════════════════════════════════════
# Entry point
# ══════════════════════════════════════════════════════════════════════════════
def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="nemo",
        description="NEMO AI Assistant — NLP-driven workflow runtime",
    )
    ap.add_argument(
        "--debug", action="store_true",
        help="Enable verbose/debug output",
    )
    ap.add_argument(
        "--demo", action="store_true",
        help="Run built-in demo workflow and exit",
    )
    ap.add_argument(
        "--run", metavar="COMMAND",
        help="Execute a single command non-interactively and exit",
    )
    return ap


def main(argv: Optional[List[str]] = None) -> None:
    import time as _time
    _startup_t0 = _time.monotonic()

    args = _build_arg_parser().parse_args(argv)

    # ── Phase 15: Startup sequence ────────────────────────────────────────────
    if _PRODUCTION_AVAILABLE:
        try:
            # Step 1: Configure logging (before anything else)
            from core.production.paths import get_log_dir as _get_log_dir
            _configure_logging(debug=args.debug, log_dir=_get_log_dir())
            # Step 2: Ensure directories exist
            _ensure_dirs()
            # Step 3-4: First-run detection (setup deferred until after runtime init)
            _first_run = _is_first_run()
            # Step 13: Register shutdown cleanup
            _reg_shutdown_cleanup()
            # Step 13: Startup cleanup of temp files
            _startup_cleanup()
        except Exception:
            pass  # Never block startup

    runtime = ORBITRuntime(debug=args.debug)

    # ── Phase 15: Post-init startup diagnostics and banner ────────────────────
    if _PRODUCTION_AVAILABLE:
        try:
            # Record startup time
            _startup_ms = (_time.monotonic() - _startup_t0) * 1000
            _PROD_METRICS.record_startup_time(_startup_ms)

            if _first_run:
                # Step 3-4: First-run setup
                fr_result = _run_first_run_setup(runtime)
                print()
                print(fr_result.setup_report)
                print()
            else:
                # Step 6: Non-fatal startup diagnostics
                _health = _run_startup_diagnostics(runtime)
                runtime._system_health = _health
                # Step 7-8: Show banner per Q3 rules
                banner = _format_startup_banner(_health, first_run=False)
                if banner:
                    print()
                    print(banner)
                    print()
        except Exception:
            pass  # Never block startup

    try:
        if args.run:

            # Non-interactive single-command mode — through Agent Controller
            print()
            from core.agent_controller import AgentRequest as _AgentRequest
            workflow = runtime.parser.parse(args.run)
            _print_workflow_preview(workflow)
            _ac_req  = _AgentRequest(text=args.run, source="cli")
            _ac_resp = runtime.agent_controller.handle(_ac_req, runtime=runtime)
            _eng_res = _ac_resp._full_engine_result or {
                "status":  "success" if _ac_resp.success else "error",
                "message": _ac_resp.response,
                "steps_passed": 0, "steps_failed": 0,
                "steps_skipped": 0, "elapsed_s": 0.0, "parse_ms": 0,
            }
            _print_result(_eng_res)

        elif args.demo:
            _print_banner()
            print(bold(f"  Running {len(_DEMO_COMMANDS)} demo command(s)…\n"))
            from core.agent_controller import AgentRequest as _AgentRequest
            for cmd in _DEMO_COMMANDS:
                print(bold(f"  › {cmd}"))
                workflow = runtime.parser.parse(cmd)
                _print_workflow_preview(workflow)
                _ac_req  = _AgentRequest(text=cmd, source="demo")
                _ac_resp = runtime.agent_controller.handle(_ac_req, runtime=runtime)
                _eng_res = _ac_resp._full_engine_result or {
                    "status":  "success" if _ac_resp.success else "error",
                    "message": _ac_resp.response,
                    "steps_passed": 0, "steps_failed": 0,
                    "steps_skipped": 0, "elapsed_s": 0.0, "parse_ms": 0,
                }
                _print_result(_eng_res)
                time.sleep(0.5)

        else:
            _run_interactive(debug=args.debug)

    finally:
        runtime.shutdown()


# ── NEMO compatibility alias ───────────────────────────────────────────────────
# NEMORuntime is the public-facing name for the runtime.
# ORBITRuntime remains as a backward-compatible internal identifier.
NEMORuntime = ORBITRuntime

if __name__ == "__main__":
    main()
