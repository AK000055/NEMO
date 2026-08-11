"""
core/user_intelligence/__init__.py
===================================
Public API for the NEMO User Intelligence & Personalization System.

Usage
-----
    from core.user_intelligence import LearningEngine, UserProfile, UserRecommendation
"""
from core.user_intelligence.learning       import LearningEngine
from core.user_intelligence.profile        import UserProfile
from core.user_intelligence.recommendations import UserRecommendation
from core.user_intelligence.metrics        import UserIntelligenceMetrics
from core.user_intelligence.preferences    import UserPreferenceSignal

__all__ = [
    "LearningEngine",
    "UserProfile",
    "UserRecommendation",
    "UserIntelligenceMetrics",
    "UserPreferenceSignal",
]
