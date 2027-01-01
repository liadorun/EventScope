"""Callable request.v1 adapter. Never loads a dataset, answer file or user profile."""
from copy import deepcopy
from decimal import Decimal
from datetime import datetime, timezone

from common.bridge import digest, require, validate_report
from ..evidence import BLANK, check_request
from ..research.exercise import Exercise
from .team import TeamTracker
from .master import MasterAgent
from .agents import AgentTeam
from .autonomous import ResearchMaster
from .lead import LeadAuthor
from .cooperation import CooperativeTeam
from .delivery import FacilitatedTeam
from .explanations import ExplainedTeam
from ..workflow_base.team import Team as ResearchTeam
from ..team_workflow.team import Team as GeneralTeam
from .analyst import Research, BatchChannel
from .config import configure, validate_plan, policy_check


# Explicit compatibility routes. The current team does not inherit historical planners.
MODEL_TEAMS = {
    "team_workflow": (GeneralTeam, "research_team_workflow_0"),
    "workflow_base": (ResearchTeam, "research_workflow_base_1"),
    "explained": (ExplainedTeam, "research_v6_1"),
    "facilitated": (FacilitatedTeam, "research_v6_0"),
    "collaborative": (CooperativeTeam, "research_v5_1"),
    "master_author": (LeadAuthor, "research_v4_1"),
    "autonomous": (ResearchMaster, "research_v4"),
    "agents": (AgentTeam, "research_v3"),
}


def seal(report):
    return digest({k:v for k,v in report.items() if k!="report_sha256"})


def finish(req,report,cfg,audit):
    doc,old=req["visible"][-1],req["previous"]
    track=report["tracking"]
    if report["category"]=="failed":
        return
    prior=old.get("unresolved",[]) if old else []
    flags=list(prior)
    if audit.get("needs_review"):
        flags.append(dict(id=doc["id"],text=next((s for s in audit["notes"] if "相差" in s),audit["notes"][-1])))
    report["unresolved"]=flags
    report["audit"]=audit
    if audit["trace"]:
        report["trace"].append(dict(tool="independent_review",id=doc["id"],actions=audit["trace"]))
    for i in audit["refs"]:
        if not any(e["id"]==doc["id"] and e["index"]==i for e in report["evidence"]):
            report["evidence"].append(dict(field="audit",id=doc["id"],index=i,quote=doc["passages"][i]))
    for note in [x["text"] for x in flags]+[x for x in audit["notes"] if "终止" in x]:
        if note not in report["risks"]:
            report["risks"].append(note)
    if audit.get("vote_note"):
        report["summary"]+=audit["vote_note"]
    for item in report["method_checks"]:
        k=item["id"]
        if k in audit["overrides"]:
            item["verified_note"]=audit["overrides"][k]
        if k in audit.get("amendments",{}):
            item["original_observation"]={name:item[name] for name in ("finding","gap","refs","revisit")}
            item.update(audit["amendments"][k],review_source="local_evidence")
            if k=="L02":
                item["revisit"]="如有更正公告，重新核对表决明细。"
    if report["category"]=="exclude":
        track.update(pending=[])
    if report["category"] in ("exclude","closed"):
        report.update(next_checks=[],missing=[])
    elif report["terms"]["vote"]=="rejected":
        report["category"]="pending"
    if doc["kind"]=="quote":
        report["cash_on_hold"]=bool(old and old.get("cash_on_hold"))
        report["summary"]=f"同股报价更新至每股 {doc['price']} 美元。本次仅收到报价，表决和监管判断沿用上期。"
    if report["category"]!="candidate" or not cfg["show_spread"]:
        report["gross_spread_pct"]=None
        report["scenario"]=None
        report["trace"]=[x for x in report["trace"] if x.get("tool")!="scenario"]
    elif report["gross_spread_pct"] is not None:
        spread=Decimal(report["gross_spread_pct"])
        report["summary"]+=f"按最近可见报价计算，未扣费价差 {spread:.2f}%，仅供复核。"
    elif report["terms"]["price_usd"] is None:
        report["summary"]+="暂无同股报价，无法计算价差。"


class Engine:
    def __init__(self,config=None,*,mode="offline_rules",plan=None,key=None,simulation=None):
        require(mode in ("offline_rules","live_model","saved_model_run","fixture"), "模式无效")
        require((simulation is not None)==(mode=="fixture"),"模拟接口与正式运行不可混用")
        require(not key or mode=="live_model","仅实测可使用密钥")
        self.plan=deepcopy(plan)
        self.mode=mode
        if mode in ("live_model","saved_model_run"):
            require(plan is not None,"需要经过核对的运行计划")
            cfg=validate_plan(self.plan,config)
        else:
            require(plan is None,"离线演练不加载正式计划")
            cfg=configure(config)
        self.cfg=cfg
        self.scope=digest(self.plan) if plan else mode
        channel=Exercise() if mode=="offline_rules" else BatchChannel(self.plan,mode,simulation=simulation,key=key)
        self.analyst=Research(cfg,mode,channel)

    def session(self,path,*,namespace,stream,policy):
        """Opt-in, persistent single-stream cursor. The shared callable remains stateless."""
        from .journal import ResearchSession
        return ResearchSession(self,path,namespace=namespace,stream=stream,policy=policy)

    def __call__(self,request):
        require((not self.plan or digest(self.plan)==self.scope) and
                self.cfg==self.analyst.config["settings"],"运行中配置或计划被改写，请重新核对")
        req=deepcopy(request)
        doc=check_request(req)
        policy_check(req["policy"])
        old=req["previous"]
        if self.plan:
            require(doc["id"] not in self.plan.get("continuation",{}).get("inherited",{}),
                    "已登记的前期材料只能通过档案读取，不能重复请求")
            require(req["as_of"]==doc["available_at"] and self.plan["policy"]==req["policy"]
                    and self.plan["prefixes"].get(doc["id"])==digest(req["visible"])
                    and (doc["kind"]=="quote" or doc["id"] in self.plan["filings"]),
                    "材料、时点或策略不在本次计划内")
        if self.cfg["planner"] in ("team_workflow","workflow_base","facilitated","explained"):
            require(req["as_of"]==doc["available_at"], "研究时点必须与当期材料一致")
        planner = self.cfg["planner"]
        route = MODEL_TEAMS.get(planner) if self.mode != "offline_rules" or planner == "team_workflow" else None
        coordinator, status = route or (MasterAgent, "research_v1.4.3")
        master = coordinator(self.analyst)
        tracker = None if issubclass(coordinator, ResearchTeam) else TeamTracker(master.analyst)
        teaching=False
        if old:
            if self.mode=="offline_rules" and old["mode"]=="fixture" and "tracking" not in old:
                teaching=True
                old.update(method_checks=[],tracking=dict(version=tracker.version,active=True),
                           meta=dict(policy_sha256=digest(req["policy"]),config_sha256=digest(self.analyst.config),
                                     card_sha256=digest(self.analyst.pack["card"])))
            else:
                from .continuation import owner
                require(old.get("report_sha256")==seal(old) and
                        old["meta"].get("scope")==owner(self,old["trigger_id"]),
                        "历史报告变动或运行计划不匹配，请从首期重放")
                teaching=old["meta"].get("teaching",False)
        if len(req["visible"])>1 and (not old or old["trigger_id"]!=req["visible"][-2]["id"]):
            # bridge.replay skips failed reports. Never leapfrog a failed date.
            report=dict(schema="report.v1",trigger_id=doc["id"],mode="fixture" if self.mode=="fixture" else "offline_rules",
                        category="failed",summary="上期处理未完成，请从失败节点重放。",error="missing_predecessor",
                        terms=deepcopy(old["terms"] if old else BLANK),changes=[],trace=[],usage=dict(calls=0,tokens=0,cached=0,attempts=[]),
                        risks=[],missing=[],next_checks=["恢复缺失材料"],evidence=[],method_checks=[],
                        meta=dict(scope=self.scope,model=self.cfg["model"],config_sha256=digest(self.analyst.config),
                                  card_sha256=digest(self.analyst.pack["card"]),policy_sha256=digest(req["policy"]),
                                  visible_sha256=digest(req["visible"]),status="missing_predecessor"))
        else:
            report = master.run(req,tracker) if route else master.run(req,tracker,finish)
            meta=report["meta"]
            meta.update(scope=self.scope,teaching=teaching,
                        status="teaching" if teaching else status)
            if report["usage"].get("cached"):
                meta.update(replayed_at=datetime.now(timezone.utc).isoformat())
            if self.plan:
                meta.update(engine_commit=self.plan["version"]["engine_commit"],split=self.plan["split"])
            if teaching:
                report["mode"]="fixture"
                report["summary"]="教学前情演练。"+report["summary"]
            if report["category"]=="failed" and not report["usage"].get("attempts"):
                report["mode"]="fixture" if self.mode=="fixture" else "offline_rules"
        master.attach(req,report)
        report["report_sha256"]=seal(report)
        return validate_report(req,report)


def build_engine(config=None,**options):
    return Engine(config,**options)
