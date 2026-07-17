"""
ORBIT — scripts/smoke_test_model_routing.py
=============================================
Operator-only smoke test for the Phase 8B ModelRouter.

Usage:
    python scripts/smoke_test_model_routing.py [--profile PROFILE] [--explain] [--live]

Options:
    --profile  Routing profile to test (default: general)
               One of: general, coding, reasoning, planning, long_context,
                       tool_use, summarization, vision, document_understanding, offline
    --explain  Show step-by-step routing explanation
    --live     Send a real inference request (requires API keys)

This script NEVER runs in pytest. It is for manual operator validation only.
No secrets are printed. No API keys are passed as arguments.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    parser = argparse.ArgumentParser(description="ORBIT Model Routing Smoke Test")
    parser.add_argument("--profile", default="general",
                        choices=[
                            "general", "coding", "reasoning", "planning",
                            "long_context", "tool_use", "summarization",
                            "vision", "document_understanding", "offline",
                        ],
                        help="Routing profile to test (default: general)")
    parser.add_argument("--explain", action="store_true",
                        help="Show step-by-step routing explanation")
    parser.add_argument("--live", action="store_true",
                        help="Send a real inference request (requires API keys)")
    args = parser.parse_args()

    print(f"\n{'='*60}")
    print(f"  ORBIT ModelRouter Smoke Test — profile={args.profile!r}")
    print(f"{'='*60}\n")

    # ── 1. Import package ──────────────────────────────────────────────────
    print("[1/5] Importing core.model_routing package...", end=" ", flush=True)
    from core.model_routing import (
        RoutingProfile, build_request_for_profile, get_model_router,
        ModelRouter, task_to_profile, TASK_CAPABILITY_MAP,
    )
    from core.models.builtin_models import register_builtin_models
    from core.models import MODEL_REGISTRY
    print("OK")

    # ── 2. Register built-in models ───────────────────────────────────────
    print("[2/5] Registering built-in models...", end=" ", flush=True)
    n = register_builtin_models(MODEL_REGISTRY)
    total = len(MODEL_REGISTRY)
    print(f"OK  ({n} new, {total} total)")

    # ── 3. Probe providers (no API calls) ─────────────────────────────────
    print("[3/5] Probing provider availability...", end=" ", flush=True)
    provider_instances = {}
    from core.providers import PROVIDER_REGISTRY
    for pname, pcls in PROVIDER_REGISTRY.items():
        try:
            kwargs = {}
            if pname == "gemini":
                import json
                cfg = json.loads(Path("config.json").read_text()) if Path("config.json").exists() else {}
                kwargs["model"] = cfg.get("gemini_model", "gemini-2.0-flash-lite")
            elif pname == "ollama":
                kwargs["model"] = "llama3.2"
            provider_instances[pname] = pcls(**kwargs)
        except Exception:
            pass
    available = [n for n, p in provider_instances.items() if p.is_available()]
    print(f"OK  (available: {available})")

    # ── 4. Route request ──────────────────────────────────────────────────
    print(f"[4/5] Routing for profile={args.profile!r}...", end=" ", flush=True)
    router = get_model_router(
        registry           = MODEL_REGISTRY,
        provider_instances = provider_instances,
        force_new          = True,
    )

    try:
        profile = RoutingProfile(args.profile)
    except ValueError:
        print(f"\nFATAL: Unknown profile {args.profile!r}")
        sys.exit(1)

    request = build_request_for_profile(profile)
    t0 = time.perf_counter()
    result = router.route(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000

    if result.success:
        print(f"OK  ({elapsed_ms:.1f} ms)")
        print(f"\n  Selected : {result.provider}/{result.model_id}")
        print(f"  Score    : {result.score:.3f}")
        print(f"  Reason   : {result.reason}")
        if result.fallback_candidates:
            for fb in result.fallback_candidates:
                print(f"  Fallback {fb.rank}: {fb.provider}/{fb.model_id} (score={fb.score:.3f})")
        if result.rejected_candidates:
            print(f"  Rejected : {len(result.rejected_candidates)} models")
            for rc in result.rejected_candidates[:3]:
                print(f"    [X] {rc.provider}/{rc.model_id}: {rc.rejection_reason}")
    else:
        print(f"FAILED ({elapsed_ms:.1f} ms)")
        print(f"\n  Reason: {result.reason}")
        if result.rejected_candidates:
            print(f"  All {len(result.rejected_candidates)} models rejected:")
            for rc in result.rejected_candidates:
                print(f"    [X] {rc.provider}/{rc.model_id}: {rc.rejection_reason}")

    if args.explain:
        print(f"\n{'='*60}")
        print("  Routing Explanation:")
        print(f"{'='*60}")
        explanation = router.explain_routing(request)
        for line in explanation.splitlines():
            # Sanitize Unicode for Windows cp1252 console compatibility
            safe = line.replace('\u2717', '[X]').replace('\u2713', '[OK]') \
                       .replace('\u2500', '-').replace('\u2502', '|') \
                       .replace('\u2550', '=')
            try:
                print(f"  {safe}")
            except UnicodeEncodeError:
                print(f"  {safe.encode('ascii', 'replace').decode('ascii')}")
        print()

    # ── 5. Live inference (optional) ──────────────────────────────────────
    if args.live:
        print(f"\n[5/5] Live inference ({result.provider}/{result.model_id})...")
        if not result.success:
            print("  SKIPPED — no model selected.")
        else:
            def inference_fn(provider: str, model_id: str, prompt: str) -> str:
                inst = provider_instances.get(provider)
                if inst is None or not inst.is_available():
                    raise RuntimeError(f"Provider {provider!r} not available")
                return inst.ask(prompt)

            prompt = "Reply with exactly: ORBIT_ROUTING_OK"
            try:
                t0 = time.perf_counter()
                response, _ = router.execute_routed(request, inference_fn, prompt)
                elapsed_ms = (time.perf_counter() - t0) * 1000
                print(f"  Response ({elapsed_ms:.0f} ms): {response[:120]!r}")
                print("  Live smoke test: PASSED")
            except Exception as exc:
                print(f"  Live smoke test: FAILED — {exc}")
    else:
        print("\n[5/5] Live inference: SKIPPED (pass --live to enable)")

    # ── Summary ───────────────────────────────────────────────────────────
    stats = router.get_routing_stats()
    print(f"\n{'='*60}")
    print(f"  Smoke test complete.")
    print(f"  Total routing requests: {stats.get('total_routing_requests', 0)}")
    print(f"  Routing successes     : {stats.get('routing_successes', 0)}")
    print(f"{'='*60}\n")

    sys.exit(0 if result.success else 1)


if __name__ == "__main__":
    main()
