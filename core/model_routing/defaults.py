"""
ORBIT — core/model_routing/defaults.py
========================================
Global MODEL_ROUTER singleton and routing configuration loader.

Lazy initialization — the singleton is created on first call to get_model_router()
to avoid circular imports and ensure ModelRegistry is populated before routing.

Config key: 'model_routing' in config.json
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

_log = logging.getLogger("orbit.model_routing.defaults")

_CONFIG_FILE = Path(__file__).resolve().parent.parent.parent / "config.json"

_DEFAULT_ROUTING_CONFIG: Dict[str, Any] = {
    "mode":                 "manual",
    "max_fallback_attempts": 2,
    "allow_experimental":   False,
    "weights": {
        "capability":       100.0,
        "provider_health":   30.0,
        "priority":          20.0,
        "preference":        25.0,
        "reliability":       20.0,
        "latency":           10.0,
        "cost":               5.0,
    },
}

# Global lazy singleton
_MODEL_ROUTER_INSTANCE: Optional[Any] = None  # ModelRouter
_ROUTING_CONFIG_CACHE:  Optional[Dict[str, Any]] = None


def _load_routing_config() -> Dict[str, Any]:
    """Load the model_routing section from config.json. Falls back to defaults."""
    cfg: Dict[str, Any] = {}
    # Deep copy defaults
    for k, v in _DEFAULT_ROUTING_CONFIG.items():
        cfg[k] = dict(v) if isinstance(v, dict) else v

    try:
        if _CONFIG_FILE.exists():
            raw    = _CONFIG_FILE.read_text(encoding="utf-8")
            loaded = json.loads(raw)
            if isinstance(loaded, dict) and "model_routing" in loaded:
                mr_cfg = loaded["model_routing"]
                if isinstance(mr_cfg, dict):
                    for k, v in mr_cfg.items():
                        if k == "weights" and isinstance(v, dict):
                            cfg["weights"].update(v)
                        else:
                            cfg[k] = v
    except Exception as exc:
        _log.warning("[ROUTING] Failed to load routing config: %s — using defaults.", exc)

    return cfg


def get_routing_config() -> Dict[str, Any]:
    """Return the cached routing configuration (loaded once)."""
    global _ROUTING_CONFIG_CACHE
    if _ROUTING_CONFIG_CACHE is None:
        _ROUTING_CONFIG_CACHE = _load_routing_config()
    return _ROUTING_CONFIG_CACHE


def get_model_router(
    registry:           Optional[Any] = None,
    provider_instances: Optional[Dict[str, Any]] = None,
    provider_manager:   Optional[Any] = None,
    force_new:          bool          = False,
) -> Any:  # ModelRouter
    """
    Get or create the global ModelRouter singleton.

    Lazy initialization — safe to call at any time after ModelRegistry is populated.

    Args:
        registry:           ModelRegistry instance. Uses global MODEL_REGISTRY if None.
        provider_instances: Dict of provider_name → provider_instance.
        provider_manager:   ProviderManager instance for health data.
        force_new:          If True, replace the existing singleton.

    Returns:
        ModelRouter singleton instance.
    """
    global _MODEL_ROUTER_INSTANCE

    if _MODEL_ROUTER_INSTANCE is not None and not force_new:
        return _MODEL_ROUTER_INSTANCE

    cfg = get_routing_config()

    # Deferred imports to avoid circular imports at module level
    from core.models import MODEL_REGISTRY
    from core.model_routing.reliability import ModelPerformanceStore
    from core.model_routing.policy import SelectionPolicy
    from core.model_routing.router import ModelRouter

    perf_store = ModelPerformanceStore()
    policy     = SelectionPolicy(
        weights           = cfg.get("weights", {}),
        name              = "default",
        performance_store = perf_store,
    )
    _MODEL_ROUTER_INSTANCE = ModelRouter(
        registry           = registry or MODEL_REGISTRY,
        policy             = policy,
        perf_store         = perf_store,
        provider_instances = provider_instances or {},
        provider_manager   = provider_manager,
    )
    _log.info("[ROUTING] ModelRouter singleton initialized.")
    return _MODEL_ROUTER_INSTANCE


# Public module-level reference (populated by get_model_router())
ROUTING_CONFIG: Dict[str, Any] = {}

# MODEL_ROUTER is None until first call to get_model_router()
MODEL_ROUTER: Optional[Any] = None
