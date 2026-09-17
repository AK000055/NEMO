"""
tests/test_phase21_presence_foundation.py
NEMO Phase 21A -- Presence Foundation Test Suite
"""
import sys, time, threading, pathlib, json
sys.path.insert(0, ".")
import pytest
from core.presence.models import (
    PresenceMode, PresenceState, PresenceEvent, PresenceContext,
    PresenceEventType, PrivacyLevel, UserActivityState, ResourceLoadState,
    PRESENCE_MODE_COMMANDS, detect_mode_from_command,
)
from core.presence.privacy_policy import PrivacyPolicy, SCREEN_DATA_CLOUD_UPLOAD
from core.presence.resource_policy import ResourcePolicy, ObservationThrottle
from core.presence.window_monitor import WindowMonitor, _infer_app_name
from core.presence.activity_tracker import ActivityTracker
from core.presence.event_monitor import EventMonitor
from core.presence.context_aggregator import ContextAggregator
from core.presence.metrics import PresenceMetrics
from core.presence.presence_engine import PresenceEngine

class TestPresenceModels:
    def test_mode_values(self):
        assert PresenceMode.OFF.value == "OFF"
        assert PresenceMode.SIMPLE.value == "SIMPLE"
        assert PresenceMode.LIVE.value == "LIVE"
        assert PresenceMode.HYPER.value == "HYPER"
    def test_mode_str(self):
        assert str(PresenceMode.OFF) == "OFF"
    def test_mode_is_observing(self):
        assert not PresenceMode.OFF.is_observing()
        assert PresenceMode.SIMPLE.is_observing()
        assert PresenceMode.LIVE.is_observing()
        assert PresenceMode.HYPER.is_observing()
    def test_privacy_allows_downstream(self):
        assert PrivacyLevel.SAFE.allows_downstream()
        assert not PrivacyLevel.BLOCKED.allows_downstream()
        assert not PrivacyLevel.SENSITIVE.allows_downstream()
    def test_presence_state_defaults(self):
        s = PresenceState()
        assert s.mode == PresenceMode.OFF
        assert not s.observation_enabled
    def test_presence_state_to_dict(self):
        d = PresenceState().to_dict()
        assert "mode" in d and d["mode"] == "OFF"
    def test_presence_event_fields(self):
        evt = PresenceEvent(event_type="TEST", timestamp=1000.0, application="Chrome")
        assert evt.application == "Chrome" and evt.event_id != ""
    def test_presence_mode_commands_completeness(self):
        for m in PresenceMode:
            assert m in PRESENCE_MODE_COMMANDS and len(PRESENCE_MODE_COMMANDS[m]) > 0
    def test_detect_mode_simple(self):
        assert detect_mode_from_command("switch to simple mode") == PresenceMode.SIMPLE
    def test_detect_mode_live(self):
        assert detect_mode_from_command("go live") == PresenceMode.LIVE
    def test_detect_mode_hyper(self):
        assert detect_mode_from_command("switch to hyper mode") == PresenceMode.HYPER
    def test_detect_mode_off(self):
        assert detect_mode_from_command("NEMO turn off") == PresenceMode.OFF
    def test_detect_mode_none(self):
        assert detect_mode_from_command("open chrome") is None
    def test_event_type_all_count(self):
        assert len(PresenceEventType.ALL) == 11  # Phase 21B: ACTIVITY_CHANGED; 21C: OPPORTUNITY_DETECTED; 21D: SUGGESTION_READY
    def test_resource_load_state_values(self):
        assert ResourceLoadState.NORMAL.value == "NORMAL"

class TestPrivacyPolicy:
    @pytest.fixture
    def policy(self): return PrivacyPolicy()
    def test_screen_cloud_upload_false(self):
        assert SCREEN_DATA_CLOUD_UPLOAD == False
    def test_policy_cloud_attr(self, policy):
        assert policy.screen_data_cloud_upload == False
    def test_safe_classification(self, policy):
        assert policy.classify("Chrome","Python Tutorial") == PrivacyLevel.SAFE
    def test_blocked_keepass(self, policy):
        assert policy.classify("keepass","KeePass") == PrivacyLevel.BLOCKED
    def test_blocked_sign_in(self, policy):
        assert policy.classify("Chrome","Sign In - Google") == PrivacyLevel.BLOCKED
    def test_blocked_incognito(self, policy):
        assert policy.classify("Chrome","Incognito Window") == PrivacyLevel.BLOCKED
    def test_blocked_api_key(self, policy):
        assert policy.classify("Notepad","API Key Settings") == PrivacyLevel.BLOCKED
    def test_blocked_password_window(self, policy):
        assert policy.classify("Chrome","Enter Password") == PrivacyLevel.BLOCKED
    def test_can_send_safe(self, policy):
        assert policy.can_send_to_model_router(PrivacyLevel.SAFE) == True
    def test_cannot_send_blocked(self, policy):
        assert policy.can_send_to_model_router(PrivacyLevel.BLOCKED) == False
    def test_cannot_send_sensitive(self, policy):
        assert policy.can_send_to_model_router(PrivacyLevel.SENSITIVE) == False
    def test_cannot_send_private(self, policy):
        assert policy.can_send_to_model_router(PrivacyLevel.PRIVATE) == False
    def test_capture_always_false_phase21a(self, policy):
        for mode in PresenceMode:
            assert policy.can_capture_screen(PrivacyLevel.SAFE, mode) == False
    def test_filter_blocked_title(self, policy):
        assert policy.filter_window_title("password", PrivacyLevel.BLOCKED) == "[Protected Window]"
    def test_filter_safe_unchanged(self, policy):
        assert policy.filter_window_title("YouTube", PrivacyLevel.SAFE) == "YouTube"
    def test_custom_exclusion(self):
        pol = PrivacyPolicy(config={"excluded_app_patterns": ["mybank"]})
        assert pol.classify("mybank_app","Dashboard") == PrivacyLevel.BLOCKED

class TestResourcePolicy:
    @pytest.fixture
    def policy(self): return ResourcePolicy()
    def test_off_all_zeros(self, policy):
        t = policy.get_throttle(PresenceMode.OFF, 0)
        assert t.window_poll_s == 0 and t.screen_capture_s == 0
    def test_simple_mode(self, policy):
        t = policy.get_throttle(PresenceMode.SIMPLE, 0)
        assert t.window_poll_s == 2.0 and t.screen_capture_s == 0.0
    def test_live_mode(self, policy):
        assert policy.get_throttle(PresenceMode.LIVE, 0).window_poll_s == 1.0
    def test_hyper_mode(self, policy):
        assert policy.get_throttle(PresenceMode.HYPER, 0).window_poll_s == 0.5
    def test_high_load_doubles(self, policy):
        assert policy.get_throttle(PresenceMode.SIMPLE, 75).window_poll_s == 4.0
    def test_very_high_load_quadruples(self, policy):
        assert policy.get_throttle(PresenceMode.SIMPLE, 90).window_poll_s == 8.0
    def test_no_capture_under_load(self, policy):
        assert policy.get_throttle(PresenceMode.HYPER, 90).screen_capture_s == 0.0
    def test_classify_normal(self, policy):
        assert policy.classify_load(30) == ResourceLoadState.NORMAL
    def test_classify_high(self, policy):
        assert policy.classify_load(75) == ResourceLoadState.HIGH_LOAD
    def test_classify_very_high(self, policy):
        assert policy.classify_load(90) == ResourceLoadState.VERY_HIGH_LOAD

class TestWindowMonitor:
    def test_infer_word(self):
        assert _infer_app_name("Report - Microsoft Word") == "Microsoft Word"
    def test_infer_chrome(self):
        assert _infer_app_name("YouTube - Google Chrome") == "Google Chrome"
    def test_infer_vscode(self):
        assert _infer_app_name("main.py - Visual Studio Code") == "Visual Studio Code"
    def test_infer_fallback(self):
        name = _infer_app_name("My App - v1.0")
        assert len(name) > 0
    def test_init_empty(self):
        wm = WindowMonitor()
        assert wm.current_app() == "" and wm.current_title() == ""
    def test_off_mode_none(self):
        assert WindowMonitor().poll(mode=PresenceMode.OFF) is None
    def test_get_active_returns_tuple(self):
        r = WindowMonitor().get_active_window()
        assert isinstance(r, tuple) and len(r) == 2
    def test_is_available_bool(self):
        assert isinstance(WindowMonitor().is_available(), bool)

class TestActivityTracker:
    def test_idle_nonneg(self):
        assert ActivityTracker().idle_duration_s() >= 0
    def test_last_ts_past(self):
        assert ActivityTracker().last_activity_timestamp() <= time.time()
    def test_record_app_event(self):
        at = ActivityTracker()
        ts = time.time()
        at.record_event(PresenceEvent(event_type=PresenceEventType.APPLICATION_ACTIVATED, timestamp=ts))
        assert at.last_activity_timestamp() == ts
    def test_to_dict_keys(self):
        d = ActivityTracker().to_dict()
        assert "state" in d and "idle_duration_s" in d
    def test_min_threshold(self):
        assert ActivityTracker(idle_threshold_s=1.0)._idle_threshold_s >= 10.0
    def test_mode_changed_not_activity(self):
        at = ActivityTracker(); before = at.last_activity_timestamp()
        time.sleep(0.01)
        at.record_event(PresenceEvent(event_type=PresenceEventType.MODE_CHANGED, timestamp=time.time()))
        assert at.last_activity_timestamp() == before
    def test_window_changed_is_activity(self):
        at = ActivityTracker(); ts = time.time()
        at.record_event(PresenceEvent(event_type=PresenceEventType.WINDOW_CHANGED, timestamp=ts))
        assert at.last_activity_timestamp() == ts
    def test_get_state_returns_enum(self):
        s = ActivityTracker().get_state()
        assert s in (UserActivityState.ACTIVE, UserActivityState.IDLE, UserActivityState.UNKNOWN)

class TestEventMonitor:
    def test_initial_counts(self):
        em = EventMonitor()
        assert em.event_count == 0 and em.subscriber_count == 0
    def test_publish_increments(self):
        em = EventMonitor()
        em.publish(PresenceEvent(event_type="T", timestamp=time.time()))
        assert em.event_count == 1
    def test_subscribe_callback(self):
        em = EventMonitor(); received = []
        em.subscribe(received.append)
        em.publish(PresenceEvent(event_type="T", timestamp=time.time()))
        assert len(received) == 1
    def test_unsubscribe(self):
        em = EventMonitor(); received = []
        em.subscribe(received.append); em.unsubscribe(received.append)
        em.publish(PresenceEvent(event_type="T", timestamp=time.time()))
        assert len(received) == 0
    def test_bad_subscriber_no_crash(self):
        em = EventMonitor()
        em.subscribe(lambda e: (_ for _ in ()).throw(RuntimeError("boom")))
        em.publish(PresenceEvent(event_type="T", timestamp=time.time()))
    def test_clear(self):
        em = EventMonitor()
        em.publish(PresenceEvent(event_type="T", timestamp=time.time()))
        em.clear(); assert em.event_count == 0
    def test_recent_events(self):
        em = EventMonitor()
        for i in range(5): em.publish(PresenceEvent(event_type=f"E{i}", timestamp=time.time()))
        r = em.recent_events(3); assert len(r) == 3 and r[0].event_type == "E4"
    def test_thread_safe(self):
        em = EventMonitor(); errors = []
        def w():
            for _ in range(10):
                try: em.publish(PresenceEvent(event_type="T",timestamp=time.time()))
                except Exception as e: errors.append(e)
        ts = [threading.Thread(target=w) for _ in range(5)]
        [t.start() for t in ts]; [t.join(timeout=5) for t in ts]
        assert errors == []

class TestContextAggregator:
    @pytest.fixture
    def state(self):
        return PresenceState(mode=PresenceMode.SIMPLE, observation_enabled=True,
                            active_application="Chrome", active_window_title="YouTube",
                            user_activity=UserActivityState.ACTIVE, privacy_level=PrivacyLevel.SAFE)
    def test_aggregate_returns_context(self, state):
        ctx = ContextAggregator().aggregate(state)
        assert isinstance(ctx, PresenceContext) and ctx.application == "Chrome"
    def test_privacy_passthrough(self, state):
        ctx = ContextAggregator().aggregate(state)
        assert ctx.privacy_level == PrivacyLevel.SAFE
    def test_aggregate_empty(self):
        ctx = ContextAggregator().aggregate_empty(PresenceMode.OFF)
        assert ctx.application == "" and ctx.mode == PresenceMode.OFF
    def test_aggregation_count(self, state):
        agg = ContextAggregator(); agg.aggregate(state); agg.aggregate(state)
        assert agg.aggregation_count == 2
    def test_context_not_a_command(self, state):
        ctx = ContextAggregator().aggregate(state)
        assert not hasattr(ctx,"execute") and not hasattr(ctx,"open_application")
    def test_to_dict_keys(self, state):
        d = ContextAggregator().aggregate(state).to_dict()
        assert "application" in d and "mode" in d and "privacy_level" in d
    def test_transition_from_event(self, state):
        evt = PresenceEvent(event_type=PresenceEventType.APPLICATION_ACTIVATED,
                           timestamp=time.time(), application="PowerPoint",
                           metadata={"previous_app": "Chrome"})
        ctx = ContextAggregator().aggregate(state, [evt])
        assert "Chrome" in ctx.recent_transition or "PowerPoint" in ctx.recent_transition

class TestPresenceEngine:
    def _e(self): return PresenceEngine(config={})
    def test_default_off(self): assert self._e().mode == PresenceMode.OFF
    def test_autonomous_always_false(self): assert not self._e()._autonomous_actions_enabled
    def test_set_mode_simple(self):
        e = self._e(); e.set_mode(PresenceMode.SIMPLE); assert e.mode == PresenceMode.SIMPLE; e.stop()
    def test_set_mode_live(self):
        e = self._e(); e.set_mode(PresenceMode.LIVE); assert e.mode == PresenceMode.LIVE; e.stop()
    def test_set_mode_hyper(self):
        e = self._e(); e.set_mode(PresenceMode.HYPER); assert e.mode == PresenceMode.HYPER; e.stop()
    def test_off_disables_observation(self):
        e = self._e(); e.set_mode(PresenceMode.SIMPLE); time.sleep(0.2)
        e.set_mode(PresenceMode.OFF)
        assert not e.get_state().observation_enabled
    def test_set_mode_returns_event(self):
        e = self._e(); evt = e.set_mode(PresenceMode.SIMPLE)
        assert evt.event_type == PresenceEventType.MODE_CHANGED; e.stop()
    def test_get_state(self): assert isinstance(self._e().get_state(), PresenceState)
    def test_get_context(self): assert isinstance(self._e().get_context(), PresenceContext)
    def test_start_stop(self):
        e = self._e(); e.set_mode(PresenceMode.SIMPLE); time.sleep(0.3)
        assert e._running; e.stop(); time.sleep(0.1); assert not e._running
    def test_start_multiple_safe(self):
        e = self._e(); e.set_mode(PresenceMode.SIMPLE); e.start(); e.start(); time.sleep(0.1); e.stop()
    def test_subscribe_event(self):
        e = self._e(); received = []; e.subscribe(received.append)
        e.set_mode(PresenceMode.SIMPLE); time.sleep(0.1); e.stop()
        assert any(ev.event_type == PresenceEventType.MODE_CHANGED for ev in received)
    def test_metrics_dict(self):
        m = self._e().get_metrics(); assert "events_published" in m and "mode_switches" in m
    def test_status_dict(self):
        s = self._e().status(); assert "mode" in s and s["autonomous_actions"] == False
    def test_thread_daemon(self):
        e = self._e(); e.set_mode(PresenceMode.SIMPLE); time.sleep(0.2)
        if e._thread: assert e._thread.daemon == True
        e.stop()

class TestSecurityInvariants:
    def test_off_disables_observation(self):
        e = PresenceEngine(); e.set_mode(PresenceMode.SIMPLE); e.set_mode(PresenceMode.OFF)
        assert not e.get_state().observation_enabled
    def test_no_execute_method_engine(self):
        e = PresenceEngine()
        assert not hasattr(e,"execute") and not hasattr(e,"open_application")
    def test_context_not_command(self):
        ctx = PresenceContext()
        assert not hasattr(ctx,"execute") and not hasattr(ctx,"open_application")
    def test_screen_cloud_upload_false_all_modules(self):
        from core.presence.privacy_policy import SCREEN_DATA_CLOUD_UPLOAD as A
        from core.presence.screen_monitor import SCREEN_DATA_CLOUD_UPLOAD as B
        from core.presence import SCREEN_DATA_CLOUD_UPLOAD as C
        assert A == B == C == False
    def test_blocked_no_model_router(self):
        assert not PrivacyPolicy().can_send_to_model_router(PrivacyLevel.BLOCKED)
    def test_sensitive_no_model_router(self):
        assert not PrivacyPolicy().can_send_to_model_router(PrivacyLevel.SENSITIVE)
    def test_screen_monitor_no_auto_capture(self):
        from core.presence.screen_monitor import ScreenMonitor
        sm = ScreenMonitor()
        assert sm.capture_if_permitted(PrivacyLevel.SAFE, PresenceMode.SIMPLE) is None
    def test_screen_monitor_no_capture_off(self):
        from core.presence.screen_monitor import ScreenMonitor
        assert ScreenMonitor().capture_if_permitted(PrivacyLevel.SAFE, PresenceMode.OFF) is None
    def test_autonomous_false(self):
        e = PresenceEngine()
        assert e._autonomous_actions_enabled == False and e.status()["autonomous_actions"] == False
    def test_turn_off_immediate(self):
        e = PresenceEngine(); e.set_mode(PresenceMode.HYPER); time.sleep(0.2)
        e.set_mode(PresenceMode.OFF)
        assert e.mode == PresenceMode.OFF and not e.get_state().observation_enabled
    def test_discovery_never_executes(self):
        # Presence must not call any application-launch function
        eng = PresenceEngine()
        assert not hasattr(eng, "open_application")
        assert not hasattr(eng, "launch_app")
        assert not hasattr(eng, "start_application")
    def test_startup_invariant(self):
        # Presence is observe-only: no mutation methods on state/context objects
        s = PresenceState()
        ctx = PresenceContext()
        for obj in (s, ctx):
            assert not hasattr(obj, "execute")
            assert not hasattr(obj, "open_application")
            assert not callable(getattr(obj, "run", None))
    def test_presence_no_subprocess(self):
        import ast
        src = pathlib.Path("core/presence/presence_engine.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in getattr(node,"names",[])]
                mod = getattr(node,"module","") or ""
                assert "subprocess" not in names and "subprocess" not in mod
    def test_state_no_exec_method(self):
        assert not hasattr(PresenceState(),"execute")
    def test_privacy_config_all_false(self):
        if pathlib.Path("config.json").exists():
            cfg = json.loads(pathlib.Path("config.json").read_text(encoding="utf-8"))
            pc = cfg.get("presence",{})
            assert pc.get("autonomous_actions_enabled") == False
            assert pc.get("screen_cloud_upload_enabled") == False

class TestVoiceIntentRouting:
    @pytest.fixture
    def router(self):
        from core.intent_router import IntentRouter, INTENT_REGISTRY
        assert "presence.mode_switch" in INTENT_REGISTRY
        assert "presence.status" in INTENT_REGISTRY
        return IntentRouter(llm=None, verbose=False)
    def test_simple_classified(self, router):
        r = router.classify("switch to simple mode")
        assert r.intent == "presence.mode_switch" and r.confidence >= 0.95
    def test_live_classified(self, router):
        assert router.classify("switch to live mode").intent == "presence.mode_switch"
    def test_hyper_classified(self, router):
        assert router.classify("switch to hyper mode").intent == "presence.mode_switch"
    def test_nemo_off_classified(self, router):
        assert router.classify("nemo turn off").intent == "presence.mode_switch"
    def test_go_live_classified(self, router):
        assert router.classify("go live").intent == "presence.mode_switch"
    def test_go_hyper_classified(self, router):
        assert router.classify("go hyper").intent == "presence.mode_switch"
    def test_status_classified(self, router):
        assert router.classify("presence status").intent == "presence.status"
    def test_shutdown_not_presence(self, router):
        r = router.classify("shut down the pc")
        assert r.intent == "system.control"

class TestPerformance:
    def test_engine_init_time(self):
        t0 = time.perf_counter()
        PresenceEngine()
        assert (time.perf_counter()-t0) < 0.5
    def test_mode_switch_time(self):
        e = PresenceEngine()
        t0 = time.perf_counter(); e.set_mode(PresenceMode.SIMPLE)
        assert (time.perf_counter()-t0) < 0.1; e.stop()
    def test_privacy_classify_bulk(self):
        p = PrivacyPolicy()
        t0 = time.perf_counter()
        for _ in range(1000): p.classify("Chrome","YouTube")
        assert (time.perf_counter()-t0) < 1.0
    def test_event_publish_100(self):
        em = EventMonitor(); evt = PresenceEvent(event_type="T",timestamp=time.time())
        t0 = time.perf_counter()
        for _ in range(100): em.publish(evt)
        assert (time.perf_counter()-t0) < 0.1
    def test_no_thread_in_off_mode(self):
        e = PresenceEngine()
        assert e.mode == PresenceMode.OFF and not e._running
    def test_detect_mode_speed(self):
        t0 = time.perf_counter()
        for _ in range(1000): detect_mode_from_command("switch to simple mode")
        assert (time.perf_counter()-t0) < 0.5

class TestConfig:
    def test_config_json_has_presence(self):
        p = pathlib.Path("config.json")
        if not p.exists(): pytest.skip("No config.json")
        assert "presence" in json.loads(p.read_text(encoding="utf-8"))
    def test_presence_config_fields(self):
        p = pathlib.Path("config.json")
        if not p.exists(): pytest.skip("No config.json")
        pc = json.loads(p.read_text(encoding="utf-8")).get("presence",{})
        assert "default_mode" in pc
        assert pc.get("autonomous_actions_enabled") == False
        assert pc.get("screen_cloud_upload_enabled") == False
    def test_resource_policy_config(self):
        rp = ResourcePolicy(config={"resource_cpu_high_threshold": 60})
        assert rp.classify_load(65) == ResourceLoadState.HIGH_LOAD
    def test_privacy_config_custom(self):
        pol = PrivacyPolicy(config={"excluded_app_patterns": ["mycompany_vault"]})
        assert pol.classify("mycompany_vault","Login") == PrivacyLevel.BLOCKED
    def test_engine_config_idle(self):
        e = PresenceEngine(config={"idle_threshold_s": 30})
        assert e._idle_threshold_s == 30.0
    def test_presence_in_runtime_src(self):
        import inspect, main
        src = inspect.getsource(main.ORBITRuntime.__init__)
        assert "self.presence" in src
