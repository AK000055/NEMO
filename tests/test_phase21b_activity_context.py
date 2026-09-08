"""
tests/test_phase21b_activity_context.py
=========================================
NEMO Phase 21B -- Activity & Context Intelligence
130+ tests across 15 groups (A-O).
"""
import pathlib, time
import pytest


class TestActivityModels:
    def test_activity_type_enum_values(self):
        from core.presence.activity_models import ActivityType
        expected = {"UNKNOWN","GENERAL_DESKTOP","CODING","DEBUGGING","WRITING",
                    "DOCUMENT_EDITING","PRESENTATION","SPREADSHEET_WORK",
                    "RESEARCH","BROWSING","COMMUNICATION","MEDIA_CONSUMPTION",
                    "FILE_MANAGEMENT","SYSTEM_CONFIGURATION","DEVELOPMENT","OTHER"}
        assert expected == {a.value for a in ActivityType}
    def test_activity_type_str(self):
        from core.presence.activity_models import ActivityType
        assert str(ActivityType.CODING) == "CODING"
    def test_activity_type_safe_parse_valid(self):
        from core.presence.activity_models import ActivityType
        assert ActivityType.safe_parse("CODING") == ActivityType.CODING
    def test_activity_type_safe_parse_invalid(self):
        from core.presence.activity_models import ActivityType
        assert ActivityType.safe_parse("NOTAREALTYPE") == ActivityType.UNKNOWN
    def test_activity_type_is_productive(self):
        from core.presence.activity_models import ActivityType
        assert ActivityType.CODING.is_productive()
        assert not ActivityType.MEDIA_CONSUMPTION.is_productive()
    def test_hypothesis_confidence_clamped_high(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        assert ActivityHypothesis(activity_type=ActivityType.CODING, confidence=1.5).confidence == 1.0
    def test_hypothesis_confidence_clamped_low(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        assert ActivityHypothesis(activity_type=ActivityType.CODING, confidence=-0.5).confidence == 0.0
    def test_hypothesis_stability_clamped(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        assert ActivityHypothesis(activity_type=ActivityType.CODING, confidence=0.7, stability=2.5).stability == 1.0
    def test_hypothesis_frozen(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(activity_type=ActivityType.CODING, confidence=0.7)
        with pytest.raises((AttributeError, TypeError)):
            h.confidence = 0.8
    def test_hypothesis_to_dict(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(activity_type=ActivityType.RESEARCH, confidence=0.65,
                               evidence=("Browser active","Stack Overflow"), application="Chrome")
        d = h.to_dict()
        assert d["activity_type"] == "RESEARCH" and d["confidence"] == 0.65
    def test_hypothesis_evidence_immutable(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(activity_type=ActivityType.CODING, evidence=["ev1","ev2"])
        assert isinstance(h.evidence, tuple)
    def test_hypothesis_with_updates(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h = ActivityHypothesis(activity_type=ActivityType.CODING, confidence=0.5)
        h2 = h.with_updates(confidence=0.8, application="VSCode")
        assert h2.confidence == 0.8 and h.confidence == 0.5
    def test_activity_history_bounded(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist = ActivityHistory(maxlen=5)
        for _ in range(10): hist.record(ActivityHypothesis(activity_type=ActivityType.CODING))
        assert hist.size <= 5
    def test_activity_history_current(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist = ActivityHistory()
        assert hist.current() is None
        h = ActivityHypothesis(activity_type=ActivityType.WRITING)
        hist.record(h); assert hist.current() == h
    def test_activity_transition_detected(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist = ActivityHistory()
        hist.record(ActivityHypothesis(activity_type=ActivityType.CODING))
        t = hist.record(ActivityHypothesis(activity_type=ActivityType.BROWSING))
        assert t is not None and t.previous == ActivityType.CODING
    def test_activity_no_transition_same_type(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist = ActivityHistory()
        hist.record(ActivityHypothesis(activity_type=ActivityType.CODING))
        assert hist.record(ActivityHypothesis(activity_type=ActivityType.CODING)) is None
    def test_activity_history_clear(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist = ActivityHistory()
        hist.record(ActivityHypothesis(activity_type=ActivityType.CODING)); hist.clear()
        assert hist.size == 0 and hist.current() is None
    def test_signal_type_constants(self):
        from core.presence.activity_models import ActivitySignalType
        assert "application" in ActivitySignalType.ALL and "window_title" in ActivitySignalType.ALL


class TestApplicationSignals:
    def test_vscode_coding(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.CODING in [s[0] for s in extract_application_signals("Visual Studio Code")]
    def test_powerpoint_presentation(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.PRESENTATION in [s[0] for s in extract_application_signals("Microsoft PowerPoint")]
    def test_word_document(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.DOCUMENT_EDITING in [s[0] for s in extract_application_signals("Microsoft Word")]
    def test_excel_spreadsheet(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.SPREADSHEET_WORK in [s[0] for s in extract_application_signals("Microsoft Excel")]
    def test_chrome_browsing(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.BROWSING in [s[0] for s in extract_application_signals("Google Chrome")]
    def test_spotify_media(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.MEDIA_CONSUMPTION in [s[0] for s in extract_application_signals("Spotify")]
    def test_slack_communication(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.COMMUNICATION in [s[0] for s in extract_application_signals("Slack")]
    def test_unknown_app_general(self):
        from core.presence.activity_signals import extract_application_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.GENERAL_DESKTOP in [s[0] for s in extract_application_signals("SomeObscureApp_v2.3")]
    def test_empty_app_no_signals(self):
        from core.presence.activity_signals import extract_application_signals
        assert extract_application_signals("") == []
    def test_weights_nonzero(self):
        from core.presence.activity_signals import extract_application_signals
        assert all(w > 0 for _, w, _ in extract_application_signals("Visual Studio Code"))


class TestWindowTitleSignals:
    def test_python_file_coding(self):
        from core.presence.activity_signals import extract_window_title_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.CODING in [s[0] for s in extract_window_title_signals("main.py - Visual Studio Code")]
    def test_debug_title_debugging(self):
        from core.presence.activity_signals import extract_window_title_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.DEBUGGING in [s[0] for s in extract_window_title_signals("Debug: main.py Breakpoint hit")]
    def test_stackoverflow_research(self):
        from core.presence.activity_signals import extract_window_title_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.RESEARCH in [s[0] for s in extract_window_title_signals("Stack Overflow async/await")]
    def test_blocked_no_signals(self):
        from core.presence.activity_signals import extract_window_title_signals
        assert extract_window_title_signals("1Password - Vault", is_blocked=True) == []
    def test_empty_no_signals(self):
        from core.presence.activity_signals import extract_window_title_signals
        assert extract_window_title_signals("") == []
    def test_youtube_media(self):
        from core.presence.activity_signals import extract_window_title_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.MEDIA_CONSUMPTION in [s[0] for s in extract_window_title_signals("My video - YouTube")]
    def test_github_development(self):
        from core.presence.activity_signals import extract_window_title_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.DEVELOPMENT in [s[0] for s in extract_window_title_signals("nemo/orbit: github.com")]
    def test_docx_document(self):
        from core.presence.activity_signals import extract_window_title_signals
        from core.presence.activity_models import ActivityType
        assert ActivityType.DOCUMENT_EDITING in [s[0] for s in extract_window_title_signals("report.docx - Microsoft Word")]


class TestDurationAndIdleSignals:
    def test_duration_boost_5min(self):
        from core.presence.activity_signals import compute_duration_boost
        assert compute_duration_boost(300.0)[0] == 0.25
    def test_duration_boost_2min(self):
        from core.presence.activity_signals import compute_duration_boost
        assert compute_duration_boost(120.0)[0] == 0.15
    def test_duration_boost_short(self):
        from core.presence.activity_signals import compute_duration_boost
        assert compute_duration_boost(5.0)[0] == 0.0
    def test_idle_penalty_no_idle(self):
        from core.presence.activity_signals import compute_idle_penalty
        assert compute_idle_penalty(0.0, 60.0) == 1.0
    def test_idle_penalty_very_idle(self):
        from core.presence.activity_signals import compute_idle_penalty
        assert compute_idle_penalty(90.0, 60.0) <= 0.30
    def test_idle_penalty_partial(self):
        from core.presence.activity_signals import compute_idle_penalty
        mult = compute_idle_penalty(30.0, 60.0)
        assert 0.30 < mult < 1.0


class TestMultiSignalInference:
    def _state(self, app="", title="", mode="SIMPLE", idle=0.0, blocked=False):
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel
        s = PresenceState(); s.active_application=app; s.active_window_title=title
        s.mode=PresenceMode(mode); s.observation_enabled=(mode!="OFF")
        s.idle_duration_s=idle
        s.user_activity=UserActivityState.ACTIVE if idle<30 else UserActivityState.IDLE
        s.privacy_level=PrivacyLevel.BLOCKED if blocked else PrivacyLevel.SAFE
        return s
    def test_off_returns_unknown(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding().infer(self._state("VS Code","main.py","OFF"))
        assert h.activity_type==ActivityType.UNKNOWN and h.confidence==0.0
    def test_vscode_python_coding(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("Visual Studio Code","main.py"))
        assert h.activity_type==ActivityType.CODING and h.confidence>0.3
    def test_powerpoint_presentation(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("Microsoft PowerPoint","deck.pptx"))
        assert h.activity_type==ActivityType.PRESENTATION
    def test_excel_spreadsheet(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("Microsoft Excel","budget.xlsx"))
        assert h.activity_type==ActivityType.SPREADSHEET_WORK
    def test_word_document(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("Microsoft Word","report.docx"))
        assert h.activity_type==ActivityType.DOCUMENT_EDITING
    def test_debug_title_boosted(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("Visual Studio Code","Debug: breakpoint"))
        assert h.activity_type in (ActivityType.DEBUGGING, ActivityType.CODING)
    def test_spotify_media(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("Spotify","Spotify Song"))
        assert h.activity_type==ActivityType.MEDIA_CONSUMPTION
    def test_stackoverflow_research(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("Google Chrome","Stack Overflow bug"))
        assert h.activity_type in (ActivityType.RESEARCH, ActivityType.BROWSING)
    def test_unknown_app_low_confidence(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("CompletelyUnknownApp_XYZ","Window"))
        assert h.confidence < 0.5
    def test_idle_reduces_confidence(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        au1=ActivityUnderstanding(config={"debounce_s":0,"idle_threshold_s":60})
        au2=ActivityUnderstanding(config={"debounce_s":0,"idle_threshold_s":60})
        h_a=au1.infer(self._state("Visual Studio Code","main.py",idle=0.0))
        h_i=au2.infer(self._state("Visual Studio Code","main.py",idle=55.0))
        assert h_a.confidence > h_i.confidence
    def test_confidence_always_valid(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        au=ActivityUnderstanding(config={"debounce_s":0})
        for app,title in [("Visual Studio Code","main.py"),("Microsoft Word","doc.docx"),("Spotify","Song"),("UnknownApp","Window")]:
            h=au.infer(self._state(app,title)); assert 0.0<=h.confidence<=1.0
    def test_has_evidence(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("Visual Studio Code","main.py"))
        assert len(h.evidence)>0
    def test_blocked_title_not_stored(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._state("BankApp","[Protected]",blocked=True))
        assert h.window_title==""


class TestTemporalSmoothing:
    def _s(self):
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel
        s=PresenceState(); s.active_application="Visual Studio Code"; s.active_window_title="main.py"
        s.mode=PresenceMode.SIMPLE; s.observation_enabled=True; s.idle_duration_s=0.0
        s.user_activity=UserActivityState.ACTIVE; s.privacy_level=PrivacyLevel.SAFE; return s
    def test_stability_increases(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        au=ActivityUnderstanding(config={"debounce_s":0}); s=self._s()
        h1=au.infer(s)
        for _ in range(10): au.infer(s)
        h2=au.infer(s); assert h2.stability>=h1.stability
    def test_stability_capped(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        au=ActivityUnderstanding(config={"debounce_s":0}); s=self._s()
        for _ in range(200): au.infer(s)
        assert au.infer(s).stability<=1.0
    def test_reset_clears_state(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        au=ActivityUnderstanding(config={"debounce_s":0}); s=self._s()
        for _ in range(5): au.infer(s)
        au.reset(); assert au.current_hypothesis() is None
    def test_ema_prevents_wild_swings(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        au=ActivityUnderstanding(config={"debounce_s":0}); s=self._s()
        cs=[au.infer(s).confidence for _ in range(5)]
        assert all(abs(cs[i+1]-cs[i])<0.6 for i in range(len(cs)-1))
    def test_brief_spotify_doesnt_hijack(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel
        au=ActivityUnderstanding(config={"debounce_s":0,"hysteresis_delta":0.15})
        s_c=self._s()
        for _ in range(10): h=au.infer(s_c)
        coding_conf=h.confidence
        s_sp=PresenceState(); s_sp.active_application="Spotify"; s_sp.active_window_title="Song"
        s_sp.mode=PresenceMode.SIMPLE; s_sp.observation_enabled=True; s_sp.idle_duration_s=0.0
        s_sp.user_activity=UserActivityState.ACTIVE; s_sp.privacy_level=PrivacyLevel.SAFE
        au.infer(s_sp)
        h_a=au.infer(s_c)
        assert h_a.activity_type!=ActivityType.MEDIA_CONSUMPTION or h_a.confidence<coding_conf


class TestActivityTransitions:
    def test_transition_tracked(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist=ActivityHistory()
        hist.record(ActivityHypothesis(activity_type=ActivityType.CODING))
        hist.record(ActivityHypothesis(activity_type=ActivityType.BROWSING))
        ts=hist.recent_transitions(5); assert len(ts)==1 and ts[0].previous==ActivityType.CODING
    def test_transition_to_dict(self):
        from core.presence.activity_models import ActivityTransition, ActivityType
        t=ActivityTransition(previous=ActivityType.CODING,current=ActivityType.RESEARCH,confidence=0.75,application="Chrome")
        d=t.to_dict(); assert d["previous"]=="CODING" and d["current"]=="RESEARCH"
    def test_multiple_transitions(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist=ActivityHistory()
        for at in [ActivityType.CODING,ActivityType.BROWSING,ActivityType.RESEARCH,ActivityType.CODING]:
            hist.record(ActivityHypothesis(activity_type=at))
        assert len(hist.recent_transitions(10))==3
    def test_no_transition_same_type(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist=ActivityHistory()
        for _ in range(5): hist.record(ActivityHypothesis(activity_type=ActivityType.CODING))
        assert len(hist.recent_transitions(10))==0


class TestTaskContext:
    def _s(self, app="Visual Studio Code"):
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel, ResourceLoadState
        s=PresenceState(); s.active_application=app; s.active_window_title="main.py"
        s.mode=PresenceMode.SIMPLE; s.observation_enabled=True; s.idle_duration_s=0.0
        s.user_activity=UserActivityState.ACTIVE; s.privacy_level=PrivacyLevel.SAFE
        s.resource_state=ResourceLoadState.NORMAL; return s
    def _h(self, act="CODING", conf=0.75):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        return ActivityHypothesis(activity_type=ActivityType.safe_parse(act), confidence=conf)
    def test_context_created(self):
        from core.presence.task_context import TaskContextManager
        ctx=TaskContextManager().build(self._s(), self._h())
        assert ctx is not None and ctx.task_id!=""
    def test_context_has_activity(self):
        from core.presence.task_context import TaskContextManager
        from core.presence.activity_models import ActivityType
        ctx=TaskContextManager().build(self._s(), self._h("CODING",0.8))
        assert ctx.inferred_activity.activity_type==ActivityType.CODING and ctx.confidence==0.8
    def test_tracks_app_history(self):
        from core.presence.task_context import TaskContextManager
        tcm=TaskContextManager()
        tcm.build(self._s("Visual Studio Code"), self._h())
        ctx=tcm.build(self._s("Google Chrome"), self._h("BROWSING"))
        assert "Visual Studio Code" in ctx.recent_apps
    def test_recent_apps_bounded(self):
        from core.presence.task_context import TaskContextManager
        tcm=TaskContextManager(config={"app_history_size":3})
        for app in ["App1","App2","App3","App4","App5"]: tcm.build(self._s(app), self._h())
        assert len(tcm.current().recent_apps)<=3
    def test_to_dict(self):
        from core.presence.task_context import TaskContextManager
        d=TaskContextManager().build(self._s(), self._h()).to_dict()
        for k in ("task_id","inferred_activity","active_application","recent_apps","session_duration_s"):
            assert k in d
    def test_history_bounded(self):
        from core.presence.task_context import TaskContextManager
        tcm=TaskContextManager(config={"history_maxlen":5})
        for _ in range(10): tcm.build(self._s(), self._h())
        assert tcm.history_size<=5
    def test_reset_session(self):
        from core.presence.task_context import TaskContextManager
        tcm=TaskContextManager(); tcm.build(self._s(), self._h()); old=tcm.task_id
        tcm.reset_session(); assert old!=tcm.task_id
    def test_no_execute(self):
        from core.presence.task_context import TaskContextManager
        assert not hasattr(TaskContextManager(),"execute") and not hasattr(TaskContextManager(),"open_application")


class TestPrivacyBoundaries:
    def test_blocked_title_no_signals(self):
        from core.presence.activity_signals import extract_window_title_signals
        assert extract_window_title_signals("1Password - Vault", is_blocked=True)==[]
    def test_blocked_suppresses_title(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel
        au=ActivityUnderstanding(config={"debounce_s":0}); s=PresenceState()
        s.active_application="1Password"; s.active_window_title="[Protected Window]"
        s.mode=PresenceMode.SIMPLE; s.observation_enabled=True; s.idle_duration_s=0.0
        s.user_activity=UserActivityState.ACTIVE; s.privacy_level=PrivacyLevel.BLOCKED
        assert au.infer(s).window_title==""
    def test_sensitive_blocks_model_router(self):
        from core.presence.privacy_policy import PrivacyPolicy
        from core.presence.models import PrivacyLevel
        p=PrivacyPolicy()
        assert not p.can_send_to_model_router(PrivacyLevel.SENSITIVE)
        assert not p.can_send_to_model_router(PrivacyLevel.BLOCKED)
    def test_screen_cloud_upload_invariant(self):
        from core.presence.privacy_policy import SCREEN_DATA_CLOUD_UPLOAD as A
        from core.presence.screen_monitor import SCREEN_DATA_CLOUD_UPLOAD as B
        from core.presence import SCREEN_DATA_CLOUD_UPLOAD as C
        assert A==B==C==False


class TestPresenceModeBehavior:
    def _s(self, mode):
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel
        s=PresenceState(); s.active_application="Visual Studio Code"; s.active_window_title="main.py"
        s.mode=PresenceMode(mode); s.observation_enabled=(mode!="OFF"); s.idle_duration_s=0.0
        s.user_activity=UserActivityState.ACTIVE; s.privacy_level=PrivacyLevel.SAFE; return s
    def test_off_unknown(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding().infer(self._s("OFF"))
        assert h.activity_type==ActivityType.UNKNOWN and h.confidence==0.0
    def test_simple_infers(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._s("SIMPLE"))
        assert h.activity_type!=ActivityType.UNKNOWN
    def test_live_infers(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._s("LIVE"))
        assert h.activity_type!=ActivityType.UNKNOWN
    def test_hyper_infers(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        from core.presence.activity_models import ActivityType
        h=ActivityUnderstanding(config={"debounce_s":0}).infer(self._s("HYPER"))
        assert h.activity_type!=ActivityType.UNKNOWN


class TestPresenceContextExtension:
    def test_context_has_activity_fields(self):
        from core.presence.models import PresenceContext
        ctx=PresenceContext()
        for f in ("activity_type","activity_confidence","activity_evidence","activity_duration_s","activity_stability"):
            assert hasattr(ctx,f)
    def test_context_activity_defaults(self):
        from core.presence.models import PresenceContext
        ctx=PresenceContext(); assert ctx.activity_type=="UNKNOWN" and ctx.activity_confidence==0.0
    def test_to_dict_has_activity_fields(self):
        from core.presence.models import PresenceContext
        d=PresenceContext(activity_type="CODING",activity_confidence=0.75,activity_evidence=["VS Code"]).to_dict()
        assert d["activity_type"]=="CODING" and d["activity_confidence"]==0.75
    def test_aggregator_with_hypothesis(self):
        from core.presence.context_aggregator import ContextAggregator
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        agg=ContextAggregator(); s=PresenceState()
        s.active_application="VS Code"; s.active_window_title="main.py"
        s.mode=PresenceMode.SIMPLE; s.observation_enabled=True; s.idle_duration_s=0.0
        s.user_activity=UserActivityState.ACTIVE; s.privacy_level=PrivacyLevel.SAFE
        h=ActivityHypothesis(activity_type=ActivityType.CODING,confidence=0.80,evidence=("App: VS Code",),stability=0.5,duration_s=60.0)
        ctx=agg.aggregate(s,[],hypothesis=h)
        assert ctx.activity_type=="CODING" and ctx.activity_confidence==0.80
    def test_aggregator_backward_compat(self):
        from core.presence.context_aggregator import ContextAggregator
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel
        agg=ContextAggregator(); s=PresenceState()
        s.active_application="VS Code"; s.active_window_title="main.py"
        s.mode=PresenceMode.SIMPLE; s.observation_enabled=True; s.idle_duration_s=0.0
        s.user_activity=UserActivityState.ACTIVE; s.privacy_level=PrivacyLevel.SAFE
        ctx=agg.aggregate(s,[]); assert ctx.activity_type=="UNKNOWN"
    def test_event_type_activity_changed(self):
        from core.presence.models import PresenceEventType
        assert hasattr(PresenceEventType,"ACTIVITY_CHANGED") and "ACTIVITY_CHANGED" in PresenceEventType.ALL


class TestMetrics:
    def test_activity_inference_counter(self):
        from core.presence.metrics import PresenceMetrics
        m=PresenceMetrics(); m.record_activity_inference(2.5); m.record_activity_inference(3.0)
        assert m.activity_inferences==2
    def test_activity_change_counter(self):
        from core.presence.metrics import PresenceMetrics
        m=PresenceMetrics(); m.record_activity_change(); m.record_activity_change()
        assert m.activity_changes==2
    def test_inference_latency_ewm(self):
        from core.presence.metrics import PresenceMetrics
        m=PresenceMetrics(); m.record_activity_inference(10.0); m.record_activity_inference(10.0)
        assert m.inference_latency_ms>0.0
    def test_to_dict_21b_fields(self):
        from core.presence.metrics import PresenceMetrics
        d=PresenceMetrics().to_dict()
        for f in ("activity_inferences","activity_changes","confidence_updates","context_updates","inference_latency_ms"):
            assert f in d
    def test_thread_safe(self):
        import threading
        from core.presence.metrics import PresenceMetrics
        m=PresenceMetrics()
        def w():
            for _ in range(100): m.record_activity_inference(1.0)
        ts=[threading.Thread(target=w) for _ in range(5)]
        for t in ts: t.start()
        for t in ts: t.join()
        assert m.activity_inferences==500
    def test_reset_clears_21b(self):
        from core.presence.metrics import PresenceMetrics
        m=PresenceMetrics(); m.record_activity_inference(1.0); m.record_activity_change(); m.reset()
        assert m.activity_inferences==0 and m.activity_changes==0


class TestSecurityInvariants:
    def test_no_subprocess_in_understanding(self):
        import ast
        src=pathlib.Path("core/presence/activity_understanding.py").read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(src)):
            if isinstance(node,(ast.Import,ast.ImportFrom)):
                names=[a.name for a in getattr(node,"names",[])]; mod=getattr(node,"module","") or ""
                assert "subprocess" not in names and "subprocess" not in mod
    def test_no_execute_on_understanding(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        au=ActivityUnderstanding()
        assert not hasattr(au,"execute") and not hasattr(au,"open_application")
    def test_no_execute_on_task_context_manager(self):
        from core.presence.task_context import TaskContextManager
        assert not hasattr(TaskContextManager(),"execute")
    def test_no_execute_on_hypothesis(self):
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        h=ActivityHypothesis(activity_type=ActivityType.CODING)
        assert not hasattr(h,"execute") and not hasattr(h,"run")
    def test_no_cloud_imports_in_signals(self):
        import ast
        src=pathlib.Path("core/presence/activity_signals.py").read_text(encoding="utf-8")
        forbidden={"requests","httpx","urllib","aiohttp","gemini","openai"}
        for node in ast.walk(ast.parse(src)):
            if isinstance(node,(ast.Import,ast.ImportFrom)):
                names={a.name for a in getattr(node,"names",[])}; mod=getattr(node,"module","") or ""
                for f in forbidden: assert f not in names and f not in mod
    def test_screen_cloud_false(self):
        from core.presence.privacy_policy import SCREEN_DATA_CLOUD_UPLOAD as A
        from core.presence.screen_monitor import SCREEN_DATA_CLOUD_UPLOAD as B
        from core.presence import SCREEN_DATA_CLOUD_UPLOAD as C
        assert A==B==C==False
    def test_no_modelrouter_in_understanding(self):
        import ast
        src=pathlib.Path("core/presence/activity_understanding.py").read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(src)):
            if isinstance(node,(ast.Import,ast.ImportFrom)):
                mod=getattr(node,"module","") or ""
                assert "model_router" not in mod.lower() and "model_routing" not in mod.lower()


class TestPerformance:
    def _s(self):
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel
        s=PresenceState(); s.active_application="Visual Studio Code"; s.active_window_title="main.py"
        s.mode=PresenceMode.SIMPLE; s.observation_enabled=True; s.idle_duration_s=0.0
        s.user_activity=UserActivityState.ACTIVE; s.privacy_level=PrivacyLevel.SAFE; return s
    def test_inference_latency_under_10ms(self):
        from core.presence.activity_understanding import ActivityUnderstanding
        au=ActivityUnderstanding(config={"debounce_s":0}); s=self._s()
        t0=time.perf_counter()
        for _ in range(100): au.infer(s)
        avg_ms=(time.perf_counter()-t0)/100*1000
        print(f"\n  [PERF] avg inference: {avg_ms:.3f}ms"); assert avg_ms<10.0
    def test_bulk_signal_extraction_fast(self):
        from core.presence.activity_signals import extract_application_signals, extract_window_title_signals
        pairs=[("Visual Studio Code","main.py"),("Microsoft Word","doc.docx"),
               ("Google Chrome","Stack Overflow"),("Spotify","Song"),("Excel","budget.xlsx")]
        t0=time.perf_counter()
        for app,title in pairs*200: extract_application_signals(app); extract_window_title_signals(title)
        elapsed_ms=(time.perf_counter()-t0)*1000
        print(f"\n  [PERF] 1000 extractions: {elapsed_ms:.1f}ms"); assert elapsed_ms<500.0
    def test_history_bounded_memory(self):
        from core.presence.activity_models import ActivityHistory, ActivityHypothesis, ActivityType
        hist=ActivityHistory(maxlen=50)
        for _ in range(500): hist.record(ActivityHypothesis(activity_type=ActivityType.CODING))
        assert hist.size<=50
    def test_task_context_history_bounded(self):
        from core.presence.task_context import TaskContextManager
        from core.presence.models import PresenceState, PresenceMode, UserActivityState, PrivacyLevel, ResourceLoadState
        from core.presence.activity_models import ActivityHypothesis, ActivityType
        tcm=TaskContextManager(config={"history_maxlen":10})
        s=self._s(); s.resource_state=ResourceLoadState.NORMAL
        h=ActivityHypothesis(activity_type=ActivityType.CODING)
        for _ in range(50): tcm.build(s,h)
        assert tcm.history_size<=10


class TestPhase21ARegression:
    def test_presence_engine_still_works(self):
        from core.presence.presence_engine import PresenceEngine
        from core.presence.models import PresenceMode
        e=PresenceEngine(); assert e.mode==PresenceMode.OFF and not e.get_state().observation_enabled
    def test_presence_engine_mode_switch(self):
        from core.presence.presence_engine import PresenceEngine
        from core.presence.models import PresenceMode
        e=PresenceEngine(); e.set_mode(PresenceMode.SIMPLE); assert e.mode==PresenceMode.SIMPLE; e.stop()
    def test_presence_singleton_importable(self):
        from core.presence import PRESENCE_ENGINE; assert PRESENCE_ENGINE is not None
    def test_21b_exports_available(self):
        from core.presence import (ActivityType, ActivityHypothesis, ActivityTransition,
                                   ActivityHistory, ActivityUnderstanding, TaskContext, TaskContextManager)
        assert ActivityType.CODING.value=="CODING"
    def test_screen_cloud_upload_false(self):
        from core.presence.privacy_policy import SCREEN_DATA_CLOUD_UPLOAD; assert SCREEN_DATA_CLOUD_UPLOAD==False
    def test_engine_get_activity_api(self):
        from core.presence.presence_engine import PresenceEngine
        e=PresenceEngine(); result=e.get_activity()
        assert result is None or str(result.activity_type)=="UNKNOWN"
    def test_engine_status_has_activity_fields(self):
        from core.presence.presence_engine import PresenceEngine
        s=PresenceEngine().status()
        assert "activity_type" in s and "activity_confidence" in s
