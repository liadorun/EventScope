"""EventScope research, tracking and version bindings for team integrations."""
from .config import BASELINE, configure, make_plan, manifest, prepare, scoped_rows
from .master import MasterAgent
from .team import Team,CaseMethods,DataProcessingAgent,TeamTracker,catalog
from .reviewer import ReviewAgent
from .analyst import Research
from .engine import build_engine
from .journal import ResearchSession
from .feedback import FeedbackAgent,for_investor
from .agents import AgentTeam
from .autonomous import ResearchMaster
from .lead import LeadAuthor
from .cooperation import CooperativeTeam
from .delivery import FacilitatedTeam
from .study import study_rows

__all__ = ["FacilitatedTeam","CooperativeTeam","study_rows","LeadAuthor","ResearchMaster","AgentTeam","FeedbackAgent","for_investor","Team","CaseMethods","DataProcessingAgent","TeamTracker","catalog","ReviewAgent","Research","ResearchSession","MasterAgent", "BASELINE", "build_engine", "configure", "make_plan", "manifest", "prepare", "scoped_rows"]
