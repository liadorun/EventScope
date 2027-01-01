"""EventScope user interface, with no network or side-effects on import."""

import sys
from pathlib import Path
_vendor = str(Path(__file__).resolve().parents[1] / "vendor")
if _vendor not in sys.path:
    sys.path.insert(0, _vendor)

from .agent import UserInteractionAgent, UserAgent
from .gateway import DeskSession, WorkbenchPort
from .research import ResearchBridge
from .model_access import interaction_model, interaction_session
from .sec import SecGateway
from .storage import LocalStore
from .watcher import TrackingWatcher
from .clock import ReplayClock, live_session
from .plans import ReleasePlanFactory
from .runtime import Workbench

__all__ = [
    "Workbench",
    "ReplayClock",
    "live_session",
    "ReleasePlanFactory",
    "interaction_model",
    "interaction_session",
    "TrackingWatcher",
    "UserInteractionAgent",
    "UserAgent",
    "DeskSession",
    "WorkbenchPort",
    "ResearchBridge",
    "SecGateway",
    "LocalStore",
]
