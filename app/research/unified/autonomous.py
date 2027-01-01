"""Model-directed investigation. Only an unchanged, reviewed submission can be released."""
from copy import deepcopy

from common.bridge import digest, require
from ..client import FULL_WIRE_BYTES
from ..research.scenarios import calculate
from .agents import AgentTeam, agent_catalog, for_model
from .autonomous_prompts import PROMPTS
from .filing import draft_report, facts, indices
from .follow_up import add_evidence, words
from .history import wire_size


def autonomous_catalog():
    roles = agent_catalog()
    roles["master"].update(name="投研总控",instruction="模型决定研究方向、分工、重查和发布。",
                           inputs="原文、历史、方法卡、团队成果",outputs="计划、任务或发布决定",
                           tools=["route","decide","lookup","read"])
    roles["research"].update(name="投研员",instruction="独立解读公告并形成研究报告。",
                             inputs="原文、前情、任务和案例方法",outputs="条款、证据和投资分析")
    roles.pop("data")
    roles["check"] = dict(name="专项核查",instruction="按委派的问题独立回查依据。",
                         inputs="任务、公告及历史资料",outputs="核查发现与局限",tools=["verify"])
    roles["review"].update(tools=["blind","inspect"],outputs="独立观察、通过或提出异议")
    return roles


class ResearchMaster(AgentTeam):
    prompts = PROMPTS
    catalog = staticmethod(autonomous_catalog)
    workflow = "v4.0"
    planner = "model"
    review_actions = ("review",)
    method_roles = ("master","research","blind","review")
    supplement_roles = ("master","research")
    memory_roles = ("master","research","check","recap","blind","review")

    def __init__(self, analyst):
        super().__init__(analyst)
        require(not self.legacy,"旧版回放协议不能用于自主研究")
        self.plans, self.checks, self.lookups = [], [], []
        self.draft = self.report = self.finding = self.scenario = None
        self.blind = self.approved = None
        self.task = None
        self.notice = None
        self.unfinished = {}

    def dispatch_info(self, agent, revision):
        role, job, reason = {
            "select":("master","read","超长材料选择完整原段"),
            "master":("master","decide","根据原文及团队成果自主决策"),
            "research":("research","revise" if self.draft else "draft","研读公告并提交完整研究"),
            "check":("check","verify","独立核对委派的问题"),
            "recap":("recap","revise" if self.recap else "reflect","回看原判断与后来证据"),
            "blind":("review","blind","独立阅读并记录审稿关注点"),
            "review":("review","inspect","比对原文、独立判断和待交付稿件"),
        }[agent]
        # Unique turn IDs also disambiguate repeated identical jobs when replaying a run.
        return role,job,reason,1,f"v4_{agent}_{len(self.log)+1}"

    def response(self, role, payload):
        prior = self.unfinished.pop(role,None)
        if prior and role=="research":
            payload = dict(payload,incomplete_draft=prior)
        answer = self.ask(role,payload)
        if self.task:
            self.events[-1]["inputs"]["task"] = self.task
        self.events[-1]["inputs"]["plan"] = len(self.plans) + int(role=="master")
        return answer

    def incomplete(self, role, answer, reason):
        """Give the planner a usable partial result without treating it as a submission."""
        self.notice = reason
        self.unfinished[role] = dict(reason=reason,response=answer)
        self.events[-1]["incomplete"] = deepcopy(self.unfinished[role])

    def submission(self):
        if self.report is None:
            return None
        return dict(for_model(self.report),recap=self.recap,
                    submitted_category=self.draft.get("category"),submitted_updates=self.draft.get("updates"),
                    submitted_sources=self.draft.get("sources"),unresolved=self.finding["unresolved"])

    def decide(self):
        board = dict(archive=self.directory, prior_calculation=self.prior,
                     remaining=self.remaining()-1,explicit_recap=self.explicit,
                     decisions=self.plans, draft=self.submission(), calculation=self.scenario,
                     research_request=(self.draft or {}).get("request"),
                     checks=self.checks,lookups=self.lookups,reviews=self.reviews,blind=self.blind,
                     approved_current=self.approved is not None,notice=self.notice)
        if self.recap and self.report is None:
            board["recap"] = self.recap
        if self.unfinished:
            board["unfinished"] = self.unfinished
        action = self.response("master",board)
        self.complete(action)
        self.notice = None
        self.plans.append(action)
        return action

    def remaining(self):
        return self.cfg["calls_per_filing"]-len(self.log)

    def lookup(self, task):
        """Lookups are limited to the verified prefix of this stream, including uncited text."""
        key = words(task.get("document"))
        doc = self.archive.get(key)
        if not doc:
            self.notice = "只能查阅 archive 中当前可见的历史材料，请核对编号。"
            return
        data = dict(document=key,as_of=doc["available_at"],source=doc["source"])
        if task.get("record") is True and doc["kind"]=="filing":
            data["record"] = next((h for h in self.old["memory"].get("history",[])
                                   if h["document"]==key),None)
        elif doc["kind"]=="quote":
            data.update(price=doc["price"],unit=doc["unit"])
        else:
            lines = dict(enumerate(doc["passages"]))
            selected = indices(task["paragraphs"],lines,key) if "paragraphs" in task else list(lines)
            data.update(passages={i:lines[i] for i in selected})
            if not selected:
                self.notice = "选取的历史段号无效，请根据目录重新选择。"
                return
        if wire_size([self.context,self.lookups,data,self.submission(),self.plans]) > FULL_WIRE_BYTES-16000:
            self.notice = "历史原文超出可用空间，请用 paragraphs 指定要查阅的原段。"
            return
        self.lookups.append(data)
        self.record("master","lookup","调阅已披露历史材料",dict(plan=len(self.plans)),
                    dict(document=key,paragraphs=list(data.get("passages",{})),
                         record="record" in data,as_of=data["as_of"]))

    def research(self):
        packet = dict(task=self.task,lookups=self.lookups,checks=self.checks,
                      prior_calculation=self.prior,prior_draft=self.draft,feedback=self.reviews)
        draft = self.response("research",packet)
        self.install_draft("research",draft)

    def install_draft(self, author, draft):
        reading = dict(draft,event=words(draft.get("event")) or draft.get("summary"))
        try:
            finding = facts(self.req,reading,self.passages)
            report = draft_report(self.req,finding,draft,self.passages)
        except ValueError as error:
            return self.incomplete(author,draft,str(error))
        self.complete(draft)
        self.events[-1]["facts"] = for_model(finding)
        self.draft,self.report,self.finding = draft,report,finding
        self.scenario = (calculate(self.req,report["terms"]) if self.cfg["show_spread"]
                         and report["category"]=="candidate" else None)
        self.record("tracking","assess","核对前后变化并按条款计算价差",{},
                    dict(changes=report["changes"],scenario=self.scenario))
        return True

    def independent_packet(self, role):
        # No current research draft, plan rationale, policy or review conclusions.
        packet = dict(task=self.task,lookups=self.lookups)
        if role=="recap" and self.recap:
            packet["prior_recap"] = self.recap
        return packet

    def contribution(self, role, answer):
        note = dict(summary=answer["summary"],
                    sources=indices(answer.get("sources"),self.passages,self.doc["id"]))
        if role=="recap" and words(answer.get("method_suggestion")):
            note["method_suggestion"] = answer["method_suggestion"]
        return note

    def independent(self, role):
        answer = self.response(role,self.independent_packet(role))
        if not words(answer.get("summary")):
            return self.incomplete(role,answer,"独立意见缺少正文")
        note = self.contribution(role,answer)
        self.complete(dict(note,submitted_sources=answer.get("sources")))
        if role=="recap":
            self.recap = note
        elif role=="check":
            self.checks.append(dict(note,task=self.task))

    def assign(self, tasks):
        if not isinstance(tasks,list) or not tasks:
            self.notice = "派单需要 tasks，请指定要执行的任务。"
            return
        for task in tasks:
            if not isinstance(task,dict):
                self.notice = "任务需要 role 与任务描述。"
                return
            role = words(task.get("role")).lower()
            if role=="lookup":
                self.lookup(task)
                if self.notice:
                    return
                continue
            if role not in ("research","check","recap"):
                self.notice = "可派给 research、check、recap 或 lookup。主管审稿使用 review。"
                return
            self.task = words(task.get("task")) or words(self.plans[-1].get("reason"))
            if role=="research":
                self.research()
            else:
                self.independent(role)
            self.task = None
            # New evidence, a rewritten report or a new recap goes back through supervision.
            self.approved = None
            if self.notice:
                return

    def send_for_review(self, plan):
        self.inspect()

    def review_packet(self, submitted):
        return dict(blind=self.blind,goals=[x.get("reason") for x in self.plans if x.get("action")=="assign"],
                    draft=submitted,checks=self.checks,lookups=self.lookups,prior_reviews=self.reviews,
                    calculation=self.scenario,focus=self.cfg["review_focus"])

    def inspect(self):
        if not self.report or (self.explicit and not self.recap):
            self.notice = "送审前请先安排投研员提交报告，并完成明确指定的复盘。"
            return
        self.approved = None
        if self.blind is None:
            observation = self.response("blind",{})
            if not words(observation.get("summary")):
                return self.incomplete("blind",observation,"主管独立阅读缺少观察")
            self.complete(observation)
            self.blind = observation
        submitted = self.submission()
        verdict = self.response("review",self.review_packet(submitted))
        decision = words(verdict.get("decision")).lower()
        reason = words(verdict.get("reason"))
        if decision not in ("pass","return") or not reason:
            return self.incomplete("review",verdict,"主管缺少审稿决定或依据")
        self.submissions.append(deepcopy(submitted))
        approve = decision=="pass"
        review = dict(decision=decision,reason=reason,draft=digest(submitted),checked_by="model",
                      target=None if approve else "master",
                      issues=[] if approve else [dict(code="review",reason=reason)])
        if approve and words(verdict.get("caveat")):
            review.update(caveat=verdict["caveat"],
                          sources=indices(verdict.get("sources"),self.passages,self.doc["id"]))
        self.reviews.append(review)
        self.complete(review)
        self.approved = review["draft"] if approve else None
        self.round += 1

    def publish(self):
        review = self.reviews[-1]
        result = deepcopy(self.report)
        if self.recap:
            # Leave method candidates in the reviewed submission for 实验评测 only.
            self.recap = {k:v for k,v in self.recap.items() if k!="method_suggestion"}
            add_evidence(result,self.doc["id"],[self.recap],self.passages,field="recap")
        if review.get("caveat"):
            refs = "、".join(map(str,review["sources"]))
            source = f"（{self.doc['id']} 原段 {refs}）" if refs else ""
            result["risks"].append("投研主管保留意见　"+review["caveat"]+source)
            add_evidence(result,self.doc["id"],[review],self.passages,field="review")
        return result

    def investigate(self, req, doc, tools, log, key):
        self.req,self.doc,self.log,self.key = req,doc,log,key
        self.old = req["previous"]
        self.archive = {d["id"]:d for d in req["visible"][:-1]}
        self.directory = [dict(document=k,kind=d["kind"],as_of=d["available_at"],
                               paragraphs=len(d.get("passages",[]))) for k,d in self.archive.items()]
        self.supplement = req["policy"]["instruction"]
        self.card = self.analyst.pack["card"]
        self.context = dict(as_of=req["as_of"],ticker=doc["ticker"],document=doc["id"])
        self.explicit = doc["id"] in self.cfg["recap_ids"]
        self.record("case","focus","加载经复核的案例方法",dict(card=self.card["id"]),self.card["checks"])
        self.passages = self.read()
        self.context.update(passages=self.passages,coverage=self.reading)
        tools.trace.append(dict(tool="read",id=doc["id"],indices=list(self.passages),**self.reading))
        self.prior = calculate(req,self.old["terms"]) if self.old and self.cfg["show_spread"] else None
        while self.remaining()>0:
            plan = self.decide()
            action = words(plan.get("action")).lower()
            if action=="assign":
                self.assign(plan.get("tasks"))
            elif action in self.review_actions:
                self.send_for_review(plan)
            elif action=="publish":
                if self.approved and self.approved==digest(self.submission()):
                    return self.publish()
                self.notice = "当前稿尚未通过主管审查。请解决争议或提交审稿。"
            elif action=="stop":
                self.cause = "master_stopped"
                raise ValueError("Master 暂停本期研究。请查看决策记录。")
            else:
                self.notice = "请选择 assign、" + "、".join(self.review_actions) + "、publish 或 stop。"
        self.cause = "insufficient_budget"
        raise ValueError("本期计划额度用完，尚未完成审稿和发布。")
