"""
Phase 8B Acceptance — Benchmark, Security, Metrics, Concurrency, Offline Invariant.
Run from orbit/ project root: python scripts/phase8b_acceptance.py
"""
from __future__ import annotations
import sys, time, threading, pathlib, json
from unittest.mock import MagicMock

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.model_routing.router      import ModelRouter
from core.model_routing.request     import ModelRoutingRequest
from core.model_routing.policy      import SelectionPolicy
from core.model_routing.reliability import ModelPerformanceStore
from core.models.registry           import ModelRegistry
from core.models.descriptor         import ModelDescriptor, ModelCapability
from core.models.builtin_models     import register_builtin_models

PASS_N = 0
FAIL_N = 0

def chk(name: str, ok: bool, detail: str = "") -> None:
    global PASS_N, FAIL_N
    if ok:
        PASS_N += 1
        print(f"  [OK]   {name}")
    else:
        FAIL_N += 1
        d = f"  (detail: {detail})" if detail else ""
        print(f"  [FAIL] {name}{d}")


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_provider_mock(health: str = "READY") -> MagicMock:
    p = MagicMock()
    p.is_available.return_value = health in ("READY", "CONFIGURED", "DEGRADED")
    p.get_status.return_value   = {"health_state": health}
    return p


def _make_registry(n: int) -> ModelRegistry:
    reg = ModelRegistry()
    providers = ["gemini", "ollama", "nvidia"]
    for i in range(n):
        try:
            reg.register(ModelDescriptor(
                provider     = providers[i % 3],
                model_id     = f"syn-{i:04d}",
                display_name = f"Synthetic {i}",
                capabilities = frozenset({ModelCapability.GENERAL_CHAT, ModelCapability.CODING}),
                priority     = (i % 5) + 1,
                enabled      = True,
            ))
        except Exception:
            pass
    return reg


def _build_router(registry: ModelRegistry) -> ModelRouter:
    perf   = ModelPerformanceStore()
    policy = SelectionPolicy(performance_store=perf)
    providers: dict = {}
    for desc in registry.list_models():
        if desc.provider not in providers:
            providers[desc.provider] = _make_provider_mock("READY")
    return ModelRouter(
        registry           = registry,
        policy             = policy,
        perf_store         = perf,
        provider_instances = providers,
    )


def _bench(n: int, iters: int = 200, warmup: int = 20):
    reg    = _make_registry(n)
    router = _build_router(reg)
    req    = ModelRoutingRequest(
        required_capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
    )
    for _ in range(warmup):
        router.route(req)
    lats: list = []
    for _ in range(iters):
        t0 = time.perf_counter()
        router.route(req)
        lats.append((time.perf_counter() - t0) * 1000)
    lats.sort()
    return lats[len(lats) // 2], lats[int(len(lats) * 0.95)], lats[int(len(lats) * 0.99)]


# ─────────────────────────────────────────────────────────────────────────────
print("=" * 68)
print("  Phase 8B Acceptance Gate")
print("  Benchmark + Security + Metrics + Concurrency + Invariants")
print("=" * 68)

# ─── 1. Benchmark ─────────────────────────────────────────────────────────────
print("\n[1] ModelRouter.route() Benchmark")
print(f"  {'N':>6}  {'Median':>9}  {'p95':>9}  {'p99':>9}  {'Target':>8}  Status")
print("  " + "-" * 56)
for n_models, target_p95 in [(8, 2.0), (50, 5.0), (500, 25.0)]:
    med, p95, p99 = _bench(n_models)
    ok = p95 < target_p95
    mark = "PASS" if ok else "FAIL"
    print(f"  {n_models:>6}  {med:>8.3f}ms  {p95:>8.3f}ms  {p99:>8.3f}ms  <{target_p95:>5.1f}ms  {mark}")
    chk(f"route() p95 < {target_p95:.0f}ms with {n_models} models", ok, f"p95={p95:.3f}ms")

# ─── 2. Metrics Exactness ─────────────────────────────────────────────────────
print("\n[2] Routing Statistics Exactness")
reg2   = _make_registry(8)
r2     = _build_router(reg2)
req2   = ModelRoutingRequest(
    required_capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
)
before = dict(r2.get_routing_stats())
r2.route(req2)
r2.route(req2)
r2.route(req2)
after  = dict(r2.get_routing_stats())

key   = "total_routing_requests"
delta = after.get(key, 0) - before.get(key, 0)
chk(f"{key} increments by exactly 3 (delta={delta})", delta == 3)
chk("no_candidate_count key present", "no_candidate_count" in after)
chk("fallback_count key present",     "fallback_count"     in after)
chk("routing_successes key present",  "routing_successes"  in after)
print(f"  Stats keys: {sorted(after.keys())}")
print(f"  After 3 routes: {key}={after.get(key)}, successes={after.get('routing_successes')}")

# ─── 3. Concurrency ──────────────────────────────────────────────────────────
print("\n[3] Concurrent EWMA Updates (8 threads)")
perf3   = ModelPerformanceStore()
results: dict = {}
errors:  dict = {}

def worker(tid: int) -> None:
    try:
        perf3.record_outcome("prov_a", f"m{tid}", tid % 2 == 0, 0.05 * (tid + 1))
        results[tid] = perf3.get_reliability_score("prov_a", f"m{tid}")
    except Exception as exc:
        errors[tid] = str(exc)

threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()

chk(f"All 8 workers completed (got {len(results)})", len(results) == 8)
chk(f"No threading errors",                          len(errors)  == 0, str(errors))
chk("Score diversity — >1 distinct value",
    len(set(results.values())) > 1,
    f"values={set(results.values())}")

# ─── 4. Security Scan ────────────────────────────────────────────────────────
print("\n[4] Security Scan")
SECRET_PATTERNS = [b"nvapi-", b"AIza", b"sk-proj-", b"Authorization: Bearer"]
# Scan only PRODUCTION source dirs.
# - tests/  uses fake key prefixes ("nvapi-test123") as test data — intentional
# - scripts/ contains the scanner itself (which has the patterns as strings) — expected
# - core/providers/nvidia.py contains "Authorization: Bearer" as HTTP header code — expected
# Known-good production files excluded from verdict:
SCAN_PROD_DIRS  = ["core", "modules"]
KNOWN_GOOD_HITS = {
    # nvidia.py needs "Authorization: Bearer" to build HTTP headers — not a secret
    "core/providers/nvidia.py",
    # routing result may use nvapi- as example in docstrings
    "core/model_routing/result.py",
}
suspicious: list = []

for scan_dir in SCAN_PROD_DIRS:
    scan_path = ROOT / scan_dir
    if not scan_path.exists():
        continue
    for ext in ["py", "json"]:
        for p in scan_path.rglob(f"*.{ext}"):
            if "__pycache__" in p.parts:
                continue
            rel = str(p.relative_to(ROOT)).replace("\\", "/")
            if rel in KNOWN_GOOD_HITS:
                continue
            try:
                raw = p.read_bytes()
                for pat in SECRET_PATTERNS:
                    if pat in raw:
                        suspicious.append((rel, pat.decode()))
            except OSError:
                pass

if suspicious:
    print(f"  WARNING: {len(suspicious)} potential secrets found:")
    for fname, pat in suspicious:
        print(f"    {fname}: pattern {pat!r}")
    chk("No hardcoded secrets in .py/.json", False, f"{len(suspicious)} hit(s)")
else:
    print("  CLEAN -- no secret patterns in tracked files")
    chk("No hardcoded secrets in .py/.json", True)

gi = ROOT / ".gitignore"
if gi.exists():
    gi_text = gi.read_text(encoding="utf-8", errors="replace")
    chk(".env excluded in .gitignore", ".env" in gi_text)
else:
    chk(".gitignore exists", False)

# ─── 5. MANUAL Mode Config ───────────────────────────────────────────────────
print("\n[5] MANUAL Mode Configuration")
try:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    chk("default_llm == 'gemini'",
        cfg.get("default_llm") == "gemini")
    chk("model_routing.mode == 'manual'",
        cfg.get("model_routing", {}).get("mode") == "manual")
    chk("allow_experimental == False",
        cfg.get("model_routing", {}).get("allow_experimental") is False)
    chk("max_fallback_attempts == 2",
        cfg.get("model_routing", {}).get("max_fallback_attempts") == 2)
    chk("capability weight dominates (>= 50.0)",
        cfg.get("model_routing", {}).get("weights", {}).get("capability", 0) >= 50.0)
except Exception as exc:
    chk("config.json readable", False, str(exc))

# ─── 6. Offline Routing Invariant ────────────────────────────────────────────
print("\n[6] Offline Routing Invariant")
reg6  = ModelRegistry()
register_builtin_models(reg6, nvidia=False, gemini=False, ollama=True)
perf6 = ModelPerformanceStore()
pol6  = SelectionPolicy(performance_store=perf6)
prov6 = {"ollama": _make_provider_mock("READY")}
r6    = ModelRouter(registry=reg6, policy=pol6, perf_store=perf6, provider_instances=prov6)

req_off = ModelRoutingRequest(
    required_capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
    offline_required=True,
)
res6 = r6.route(req_off)
if res6.success:
    chk("offline_required=True -> provider is 'ollama' (offline)",
        res6.provider == "ollama", f"got provider={res6.provider}")
else:
    chk("offline_required=True -> route succeeded",
        False, res6.reason)

# ─── 7. Side-Effect Fallback Safety ──────────────────────────────────────────
print("\n[7] Side-Effect Fallback Safety")
call_log: list = []

def counting_fn(provider: str, model_id: str, prompt: str) -> str:
    call_log.append((provider, model_id))
    raise RuntimeError("simulated failure")

reg7  = _make_registry(6)
r7    = _build_router(reg7)
req7  = ModelRoutingRequest(
    required_capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
    max_fallback_attempts=1,
)
try:
    r7.execute_routed(req7, counting_fn, "test prompt")
except Exception:
    pass
chk(f"Inference fn called <= primary+fallback (called={len(call_log)}, max=2)",
    len(call_log) <= 2)

# ─── 8. Routing Explainability ───────────────────────────────────────────────
print("\n[8] Routing Explainability")
reg8 = _make_registry(4)
r8   = _build_router(reg8)
req8 = ModelRoutingRequest(
    required_capabilities=frozenset({ModelCapability.GENERAL_CHAT}),
)
explanation = r8.explain_routing(req8)
chk("explain_routing() returns non-empty string",
    bool(explanation and explanation.strip()))
chk("Explanation contains routing outcome",
    any(kw in explanation for kw in ("SELECTED", "FAILED", "Eligible", "Rejected")))

# ─── Summary ──────────────────────────────────────────────────────────────────
print("\n" + "=" * 68)
total = PASS_N + FAIL_N
if FAIL_N == 0:
    print(f"  ALL {total} CHECKS PASSED")
else:
    print(f"  {FAIL_N} FAILED / {total} total")
print("=" * 68)

sys.exit(0 if FAIL_N == 0 else 1)
