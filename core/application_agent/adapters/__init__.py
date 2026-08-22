"""core/application_agent/adapters/__init__.py"""
from core.application_agent.adapters.base import ActionResult, ApplicationAdapter
from core.application_agent.adapters.word import WordAdapter
from core.application_agent.adapters.powerpoint import PowerPointAdapter
from core.application_agent.adapters.excel import ExcelAdapter
from core.application_agent.adapters.generic import GenericAdapter

__all__ = [
    "ApplicationAdapter", "ActionResult",
    "WordAdapter", "PowerPointAdapter", "ExcelAdapter", "GenericAdapter",
]
