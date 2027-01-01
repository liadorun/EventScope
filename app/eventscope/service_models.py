"""Per-workspace 研究后端 product clients. No 实验评测 study state or evaluation data is used."""

import json
import providers

from common.bridge import require
from research.learning.library import Library, index_path
from research.unified import BASELINE, build_engine
from user.language import FILES, RELATE, MATCH, session_model
from user.model_access import interaction_session
from user.plans import ReleasePlanFactory
from user.research import ResearchBridge


class _HistoryPlan(ReleasePlanFactory):
    @property
    def mode(self):
        # Keep the dev split and identify the true material source in receipts.
        return "offline"


def _load_library():
    # The team_workflow workspace reports library_unavailable if the package was incomplete.
    return Library.local() if index_path().is_file() else None


def clients(folder, source, key, limit):
    """Explicit opt-in; research, follow-ups and interaction share durable billing."""
    require(isinstance(key, str) and key.strip() and type(limit) is int and limit > 0,
            "开启模型需要显式提供密钥和正整数调用额度。")
    ui = interaction_session(directory=folder, approved_calls=limit, key=key)
    library = _load_library()
    target = ui.settings.profile
    require(target is not None, "请先选择并确认模型服务。")
    require(providers.usage()["limit"] == limit, "工作区与本机每日额度不一致。")

    def budget(scope, per):
        return providers.Budget(target, scope, per)

    ui.throttle = budget("interaction", ui.settings.per_filing)

    def approve(plan, *, question=None):
        require(target is providers.current(), "模型配置已变化，请重新打开工作区。")
        require(plan["source_mode"] == ("offline" if source == "history" else "live")
                and plan["policy"] == BASELINE and plan["config"]["planner"] == "team_workflow"
                and bool(question) == bool(plan.get("follow_up")), "当前资料、配置或补查授权不一致。")
        engine = build_engine(mode="live_model", plan=plan, key=key)
        engine.analyst.channel.throttle = budget(engine.scope, plan["request_limit"])
        return engine

    factory = _HistoryPlan if source == "history" else ReleasePlanFactory
    plans = factory(approve, mode="live", authorize_follow_up=approve, directory=folder/"private")
    bridge = ResearchBridge(engine_factory=plans, policy=plans.policy, library=library, version="分工协作研究")
    return session_model(ui), bridge, lambda: providers.usage()["calls"]


def fixture_reply(messages):
    """Neutral, clearly labelled replies for wiring tests, never for scoring."""
    system = messages[0]["content"]
    if system == FILES:
        return dict(document_ids=[], reason="离线联调，仅按已提供文件测试取件。")
    if system == RELATE:
        docs = json.loads(messages[1]["content"])["candidates"]
        return dict(items=[dict(accession=d["accession"], relation="uncertain",
                                reason="离线联调，未分析关联。") for d in docs])
    if system == MATCH:
        return "离线联调，未分析偏好。"
    return dict(action="clarify", message="离线联调不理解自由文本，请使用明确的操作按钮。")
