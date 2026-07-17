import sys, time, threading, pathlib
sys.path.insert(0, r'c:\Users\LENOVO\orbit')

from core.model_routing.router import ModelRouter
from core.model_routing.request import ModelRoutingRequest
from core.models.model_registry import ModelRegistry
from core.models.model_descriptor import ModelDescriptor, ModelCapability, Modality
from core.model_routing.reliability import ModelPerformanceStore

def make_registry(n):
    reg = ModelRegistry()
    providers = ['gemini','ollama','nvidia']
    for i in range(n):
        try:
            reg.register(ModelDescriptor(
                provider=providers[i%3], model_id=f'syn-{i:04d}',
                display_name=f'Syn {i}',
                capabilities=frozenset({ModelCapability.GENERAL_CHAT, ModelCapability.CODING}),
                input_modalities=frozenset({Modality.TEXT}),
                output_modalities=frozenset({Modality.TEXT}),
                context_window=128000, priority=(i%5)+1, enabled=True, is_local=False,
            ))
        except: pass
    return reg

def bench(n, iters=200, warmup=20):
    reg = make_registry(n)
    router = ModelRouter(registry=reg)
    req = ModelRoutingRequest.for_capability('t','r',frozenset({ModelCapability.GENERAL_CHAT}))
    for _ in range(warmup): router.route(req)
    lats = []
    for _ in range(iters):
        t0 = time.perf_counter()
        router.route(req)
        lats.append((time.perf_counter()-t0)*1000)
    lats.sort()
    return lats[len(lats)//2], lats[int(len(lats)*0.95)], lats[int(len(lats)*0.99)]

PASS = 0; FAIL = 0
def chk(name, ok):
    global PASS, FAIL
    PASS+=1 if ok else None
    FAIL+=1 if not ok else None
    print(f"  {'[OK]' if ok else '[FAIL]'} {name}")

print('=== BENCHMARK ===')
for n, tgt in [(8,2.0),(50,5.0),(500,25.0)]:
    med,p95,p99 = bench(n)
    ok = p95 < tgt
    chk(f'route() p95<{tgt}ms with {n} models (p95={p95:.3f}ms)', ok)
    print(f'       median={med:.3f}ms  p95={p95:.3f}ms  p99={p99:.3f}ms')

print()
print('=== METRICS EXACTNESS ===')
reg2 = make_registry(8)
r2 = ModelRouter(registry=reg2)
req2 = ModelRoutingRequest.for_capability('t','r2',frozenset({ModelCapability.GENERAL_CHAT}))
b = dict(r2.get_routing_stats())
r2.route(req2); r2.route(req2); r2.route(req2)
a = dict(r2.get_routing_stats())
delta = a.get('routing_requests',0) - b.get('routing_requests',0)
chk(f'routing_requests delta==3 (got {delta})', delta==3)
print(f'  stats keys: {sorted(a.keys())}')
print(f'  before: {b}')
print(f'  after:  {a}')

print()
print('=== CONCURRENCY ===')
perf = ModelPerformanceStore()
results, errors = {}, {}
def worker(tid):
    try:
        perf.record_outcome('p_a', f'model-{tid}', tid%2==0, 0.05*(tid+1))
        results[tid] = perf.get_reliability_score('p_a', f'model-{tid}')
    except Exception as e: errors[tid] = str(e)
threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
for t in threads: t.start()
for t in threads: t.join()
chk(f'All 8 workers completed (got {len(results)})', len(results)==8)
chk(f'No threading errors (got {len(errors)})', not errors)
chk('Score diversity (>1 unique scores)', len(set(results.values()))>1)

print()
print('=== SECURITY SCAN ===')
PATTERNS = [b'nvapi-', b'AIza', b'sk-proj-', b'Authorization: Bearer']
ROOT = pathlib.Path(r'c:\Users\LENOVO\orbit')
hits = []
for ext in ['py','json']:
    for p in ROOT.rglob(f'*.{ext}'):
        if any(x in str(p) for x in ['.git','__pycache__','.gemini']):
            continue
        try:
            raw = p.read_bytes()
            for pat in PATTERNS:
                if pat in raw:
                    hits.append((str(p.relative_to(ROOT)), pat.decode()))
        except: pass
if hits:
    print(f'  WARNING: {len(hits)} potential secrets:')
    for f,p in hits: print(f'    {f}: pattern {p!r}')
    chk('No secrets in tracked files', False)
else:
    print('  CLEAN - no secret patterns found')
    chk('No secrets in tracked files', True)
gi = ROOT / '.gitignore'
if gi.exists():
    gc = gi.read_text(errors='replace')
    env_ok = '.env' in gc
    chk('.env in .gitignore', env_ok)
else:
    chk('.gitignore exists', False)

print()
print(f'=== SUMMARY: PASS={PASS} FAIL={FAIL} ===')
sys.exit(0 if FAIL==0 else 1)
