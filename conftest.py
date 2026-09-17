# conftest.py — ORBIT project-level pytest configuration
#
# Standalone validation/test SCRIPTS in the repository root and tests/
# use their own runner harness and call sys.exit() at module level.
# They are NOT pytest modules (no class Test*, no def test_*).
#
# Listing them here prevents pytest collection from crashing with
# INTERNALERROR when running from the repository root.
#
# These scripts are still executed explicitly as part of acceptance gates:
#   python test_llm_engine.py
#   python validate_agent_routing.py
#   python tests/test_provider_manager.py
#   etc.
#
# pytest runs: python -m pytest tests/   (or python -m pytest from root)
# Manual runs: python <script>.py

collect_ignore = [
    # ── Root-level standalone validation/runner scripts ───────────────────
    "test_agent_planner.py",
    "test_app_discovery.py",
    "test_context.py",
    "test_gemini_direct.py",
    "test_llm_engine.py",
    "test_memory_engine.py",
    "test_nlp_parser.py",
    "test_routine_engine.py",
    "test_routine_regression.py",
    "test_runtime_fixes.py",
    "test_tool_registry.py",
    "test_vision_v1.py",
    "test_voice_routing.py",

    # ── tests/ directory standalone runner (sys.exit at module level) ─────
    "tests/test_provider_manager.py",
    "tests/test_decision_router.py",      # standalone script — sys.exit(1) at module level
    "tests/test_execution_monitor.py",    # standalone script — sys.exit(1) at module level
]

# Operator smoke-test scripts should never be collected by pytest
collect_ignore_glob = [
    "scripts/smoke_test_*.py",
]
