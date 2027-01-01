"""Model-led filing research. One coordinator per trigger, no cross-user state."""
from copy import deepcopy

from common.bridge import digest, require
from ..model import compact, decode
from ..research.scenarios import calculate
from .config import reading_policy
from .filing import indices, facts, draft_report
from .follow_up import add_evidence, commit_research, legacy_notes, prepare_follow_up, words
from .history import commit, factual_context, recall, wire_size
from ..client import FULL_WIRE_BYTES
from .prompts import PROMPTS


def legacy_agent_catalog():
    """Describe the active workflow separately from historical receipts."""
    roles = {
        "master": ("流程调度", "本地程序按材料类型和审稿意见安排下一步。", "公告或报价、审稿决定", "下一项任务", ["route","decide"]),
        "case": ("案例方法", "本地载入从书中案例提炼的方法。模型决定如何使用。", "经复核的方法卡", "研究线索和适用条件", ["focus"]),
        "data": ("公告解读", "模型通读公告，识别事件、条件和本期新增信息。", "当期原文、前情、案例方法", "事实、来源和研究问题", ["read","inspect"]),
        "research": ("投资分析", "模型独立判断研究价值，解释机会、反证和不确定性。", "原文、解读、历史和计算结果", "研究意见、风险和后续观察", ["draft","revise"]),
        "review": ("投研主管", "模型对照原文，挑战论证，判断遗漏是否会误导投资者。", "原文、前情、事实和草稿", "通过、退回分析或重读公告", ["inspect"]),
        "tracking": ("计算与记录", "本地对比条款、计算价差、保存通过审稿的意见。单独的报价只更新行情。", "上期记录和本期变化", "价差、变动与研究记录", ["assess","commit"]),
    }
    return {k:dict(name=name,instruction=instruction,inputs=ins,outputs=outs,tools=tools)
            for k,(name,instruction,ins,outs,tools) in roles.items()}


def agent_catalog():
    roles = legacy_agent_catalog()
    roles["data"].update(inputs="公告原文、此前条款及来源",outputs="独立解读与条款更新建议")
    roles["research"].update(inputs="公告原文、历史研究、案例方法和上期计算",outputs="独立投资分析和观察清单")
    roles["recap"] = dict(name="独立复盘",instruction="对照原始研究及先后披露，辨别结果与推理依据。",
                         inputs="原文、历史研究与原段",outputs="复盘意见及依据",tools=["reflect","revise"])
    roles["review"].update(inputs="原文、前情与各角色独立稿件",outputs="通过或指定一位作者修订")
    return roles


def for_model(finding):
    """The source text is already in passages. Preserve field attribution by id."""
    result = {k:v for k,v in finding.items() if k!="evidence"}
    result["evidence"] = [{k:e[k] for k in ("id","index","field")} for e in finding["evidence"]]
    return result


class AgentTeam:
    """The host routes proposals. The four model roles have independent contexts."""
    prompts = PROMPTS
    catalog = staticmethod(agent_catalog)
    workflow = "v3.0"
    planner = "local"
    method_roles = ("analyst","review")
    supplement_roles = ("reader","analyst")
    memory_roles = ("analyst","recap","review")

    def __init__(self, analyst):
        self.analyst = analyst
        self.cfg = analyst.cfg
        self.events = []
        self.reviews = []
        self.submissions = []
        self.recap = None
        self.round = 1
        self.reading = None
        self.stage = "route"
        # Only an explicit legacy fixture can replay the archived structured H/Q protocol.
        self.legacy = analyst.channel.legacy_protocol
        self.assessment = None
        self.repaired = False
        self.cause = None

    def record(self, role, job, reason, inputs, output, source="local"):
        i = len(self.events)
        self.events.append(dict(id=i+1, parent=i or None, round=self.round, role=role, job=job,
                                reason=reason, inputs=inputs, output=deepcopy(output),
                                source=source, status="ok"))

    def dispatch_info(self, agent, revision):
        role, job, reason = {
            "select": ("data","read","超长公告先按目录选择需要精读的原段"),
            "reader": ("data","inspect","识别事件、证据及对上期判断有意义的变化"),
            "analyst": ("research","revise" if revision else "draft","判断是否存在值得追踪的机会及其反面依据"),
            "recap": ("recap","revise" if revision else "reflect","独立回顾历史原判及依据"),
            "review": ("review","inspect","独立核对事实、风险、推断和投资者价值"),
        }[agent]
        minimum = {"select":4,"reader":3 if self.round==1 else 2,"analyst":2,"recap":2,"review":1}[agent]
        return role, job, reason, minimum, agent + ("_again" if self.round>1 else "")

    def history_for(self, agent, entries, available):
        return recall(entries, self.archive, available)

    def ask(self, agent, payload, *, revision=None, repair=False):
        """Independent contexts. No output vocabulary, sentence or quote matching."""
        role, job, reason, minimum, name = self.dispatch_info(agent, revision)
        stage = name + ("_repair" if repair else "")
        self.stage = stage
        remaining = self.cfg["calls_per_filing"] - len(self.log)
        if remaining < minimum:
            self.cause = "revision_budget" if revision else "insufficient_budget"
            raise ValueError("本期剩余额度不足以完成研究和审稿，未提交。")
        packet = dict(self.context, previous=factual_context(self.old), **payload)
        if agent in self.method_roles:
            packet["method"] = self.card
        if agent in self.supplement_roles:
            packet["supplement"] = self.supplement
        if revision:
            packet["revision"] = revision
        if repair:
            packet["format_hint"] = "上次响应无法解析。请依据相同材料重新作答，只输出一个完整 JSON 对象。"
        access = None
        if agent in self.memory_roles and self.old:
            state = self.old["memory"]
            if self.legacy:
                packet["previous"].update(legacy_notes(state))
            # Reserve space for the current text, the prompt and request envelope first.
            available = FULL_WIRE_BYTES - wire_size(packet) - wire_size(self.prompts[agent]) - 2048
            memory = self.history_for(agent, state.get("history",[]), available)
            packet["previous"].update(memory)
            access = dict(included=[x["document"] for x in memory["history"]],
                          omitted=memory["omitted"],evidence_omitted=memory["evidence_omitted"])
            if "coverage" in memory:
                access["coverage"] = memory["coverage"]
                access["views"] = [x["document"] for x in memory["history"] if "view" in x]
        messages = [dict(role="system",content=self.prompts[agent]),
                    dict(role="user",content=compact(packet))]
        channel = self.analyst.channel
        start = len(self.log)
        self.cause = "transport"
        try:
            answer = channel.turn(self.doc["id"],self.key,stage,messages,self.log)
        finally:
            attempts = self.log[start:]
            self.record(role,job,reason,dict(stage=stage,documents=[self.doc["id"]],
                        paragraphs=len(packet.get("passages",{})),attempts=len(attempts)),
                        None,channel.mode(attempts) if attempts else "local")
            if access is not None:
                self.events[-1]["inputs"]["history"] = access
            self.events[-1]["status"] = "failed"
        self.cause = "invalid_reply"
        try:
            return decode(answer)
        except ValueError:
            # Preserve the budget for every remaining role. Never auto-accept a draft.
            left = self.cfg["calls_per_filing"] - len(self.log)
            if self.repaired or left < minimum:
                raise
            self.repaired = True
            return self.ask(agent,payload,revision=revision,repair=True)

    def complete(self, output):
        """An unparsable reply remains a failed step, never a completed review."""
        self.events[-1].update(status="ok", output=deepcopy(output))
        self.cause = None

    def read(self):
        lines = dict(enumerate(self.doc["passages"]))
        self.reading = reading_policy(self.cfg,self.doc)
        if self.reading["strategy"] == "full_text":
            return lines
        # No keyword ranking. The model decides which complete paragraphs to open.
        require(self.cfg["calls_per_filing"]>=4, "超长公告选读还需一次请求，当前预算未启动")
        preview = {i:(s if len(s)<=140 else s[:90]+" … "+s[-50:]) for i,s in lines.items()}
        room = self.reading["max_chars"]
        reply = self.ask("select",dict(preview=preview,character_budget=room))
        chosen = {}
        for i in indices(reply.get("paragraphs"),lines,self.doc["id"]):
            if len(lines[i])<=room:
                chosen[i] = lines[i]
                room -= len(lines[i])
        require(chosen,"模型选择的段落无法在本次容量内完整读取")
        self.complete(dict(paragraphs=sorted(chosen), reason=reply.get("reason")))
        self.reading.update(opened=sorted(chosen),unread=len(lines)-len(chosen))
        return dict(sorted(chosen.items()))

    def investigate(self, req, doc, tools, log, key):
        self.doc, self.log, self.key = doc, log, key
        self.old = req["previous"]
        self.archive = {d["id"]:d for d in req["visible"][:-1]}
        self.supplement = req["policy"]["instruction"]
        self.card = self.analyst.pack["card"]
        self.context = dict(as_of=req["as_of"], ticker=doc["ticker"], document=doc["id"])
        self.record("case","focus","向投研员和主管提供案例方法",
                    dict(card=self.card["id"]),self.card["checks"])
        passages = self.read()
        self.context.update(passages=passages,coverage=self.reading)
        tools.trace.append(dict(tool="read",id=doc["id"],indices=list(passages),**self.reading))
        # Even though requests are sequential, neither first reading depends on the other.
        prior = None
        if self.old and self.cfg["show_spread"]:
            prior = dict(calculate(req,self.old["terms"]),basis="上期已记录条款，须核对本期变化")
        target, revision, recap = None, None, None
        for self.round in (1,2):
            if target in (None,"reader"):
                reading = self.ask("reader",{},revision=revision)
                finding = facts(req,reading,passages)
                self.complete(for_model(finding))
                self.events[-1]["submitted"] = deepcopy(reading)
                scenario = None
                if self.cfg["show_spread"] and "candidate" in finding["category_options"]:
                    scenario = calculate(req,finding["terms"])
                self.record("tracking","assess","核算拟更新条款的影响，供主管核查",
                            dict(previous=(self.old or {}).get("trigger_id")),
                            dict(changes=finding["changes"],scenario=scenario))
            if target in (None,"analyst"):
                draft = self.ask("analyst",dict(calculation=prior),revision=revision)
                require(words(draft.get("summary")), "投研员未给出研究意见")
                self.complete(draft)
            report = draft_report(req,finding,draft,passages)
            assessment = {}
            if self.legacy:
                assessment = prepare_follow_up(req,draft,passages,report)
                add_evidence(report,doc["id"],assessment["hypotheses"]+assessment["follow_up"],passages)
            triggers = [k for k,flag in (
                ("closed",report["category"]=="closed"), ("requested",doc["id"] in self.cfg["recap_ids"]),
                ("reader",finding["request_recap"]), ("analyst",draft.get("request_recap") is True)) if flag]
            self.record("master","decide","汇合独立初稿，按需要安排复盘",{},
                        dict(recap_triggers=triggers, revision_target=target))
            if target=="recap" or (triggers and recap is None):
                submitted_recap = self.ask("recap",{},revision=revision if target=="recap" else None)
                require(words(submitted_recap.get("summary")),"复盘缺少正文")
                recap = dict(summary=submitted_recap["summary"],
                             sources=indices(submitted_recap.get("sources"),passages,doc["id"]))
                self.complete(dict(recap,submitted_sources=submitted_recap.get("sources")))
            if recap:
                add_evidence(report,doc["id"],[recap],passages,field="recap")
            # Attribute each role once on the wire. Preserve the full reviewed version for 实验评测.
            reviewed = dict(for_model(report),**assessment)
            reviewed["recap"] = recap
            self.submissions.append(deepcopy(reviewed))
            author = {k:v for k,v in reviewed.items()
                      if k not in ("terms","changes","event_description","recap","method_checks")}
            material = dict(facts=for_model(finding),calculation=scenario,draft=author,recap=recap,
                            submitted_category=draft.get("category"),submitted_sources=draft.get("sources"),
                            focus=self.cfg["review_focus"])
            if recap:
                material["recap_submitted_sources"] = submitted_recap.get("sources")
            if revision:
                material["prior_objection"] = dict(target=target,reason=revision["reason"])
            verdict = self.ask("review",material)
            decision = words(verdict.get("decision")).lower()
            reason = words(verdict.get("reason"))
            targets = {"revise":"analyst","reread":"reader"}
            if recap:
                targets["revise_recap"] = "recap"
            require((decision=="pass" or decision in targets) and reason,
                    "主管未给出明确的审稿结论和理由")
            approve = decision=="pass"
            target = targets.get(decision)
            code = {"reader":"evidence","analyst":"research_quality","recap":"retrospective"}
            review = dict(checked_by="model",decision="pass" if approve else "return",target=target,
                          reason=reason,draft=digest(reviewed),issues=[] if approve else
                          [dict(code=code[target],reason=reason)])
            caveat = words(verdict.get("caveat"))
            if approve and caveat:
                refs = indices(verdict.get("sources"),passages,doc["id"])
                review.update(caveat=caveat,sources=refs)
                source = f"（{doc['id']} 原段 {'、'.join(map(str,refs))}）" if refs else ""
                report["risks"] = report["risks"] + ["投研主管保留意见　" + caveat + source]
                add_evidence(report,doc["id"],[review],passages,field="review")
            self.reviews.append(review)
            self.complete(review)
            if approve:
                self.assessment, self.recap = assessment, recap
                return report
            if self.round==2 or len(log)+2>self.cfg["calls_per_filing"]:
                self.cause = "review_blocked" if self.round==2 else "revision_budget"
                raise ValueError("主管仍有实质异议，未提交该期判断。详见审稿记录。")
            prior_draft = {"analyst":draft,"reader":reading,"recap":recap}[target]
            revision = dict(decision=decision,reason=reason,prior_draft=prior_draft)

    def run(self, req, tracker):
        doc = tracker.check_history(req)
        quote = doc["kind"]=="quote"
        self.record("master","route","使用当时可见的材料及上次有效判断",
                    dict(trigger=doc["id"]), "更新报价" if quote else "研读公告")
        report = self.analyst.process(req,None if quote else self.investigate)
        checks = report["next_checks"]
        tracker.reconcile(req,report)
        if report["category"]=="failed":
            return report
        # Do not replace the analyst's watch list with a generic checklist.
        report["next_checks"] = checks
        old = req["previous"] or {}
        if report["category"]!="candidate" or not self.cfg["show_spread"]:
            report.update(scenario=None,gross_spread_pct=None)
            report["trace"] = [t for t in report["trace"] if t["tool"]!="scenario"]
        if quote:
            report["summary"] = f"同股报价更新至 {doc['price']} 美元。"
            if old.get("memory",{}).get("last_view"):
                prior = old["memory"]["last_view"].get("delivery",{})
                if prior.get("status") in ("partial","unreviewed","disputed"):
                    report["summary"] += "上期仍有未核实内容，本次报价不能消除疑点。"
                else:
                    report["summary"] += "沿用上次公告的交易判断。"
            if report["gross_spread_pct"] is not None:
                report["summary"] += f"未扣费价差约 {float(report['gross_spread_pct']):.2f}%。"
            self.record("tracking","assess","仅报价变化，不增加公告事实",{},report["changes"])
        review = self.reviews[-1] if self.reviews else None
        if self.legacy:
            memory = commit_research(req,report,self.assessment,review,self.recap)
        else:
            memory = commit(req,report,review,self.recap)
        self.record("tracking","commit","记录本次变化，保留原判断供下期比较",
                    dict(previous=old.get("trigger_id")),dict(sequence=memory["sequence"],head=memory["head"]))
        return report

    def attach(self, req, report):
        failed = report["category"]=="failed"
        quote = req["visible"][-1]["kind"]=="quote"
        team = dict(schema="team.v1",profile="agents",catalog_sha256=digest(self.catalog()),
                    workflow="structured_fixture" if self.legacy else self.workflow,
                    events=self.events,submissions=self.submissions,
                    reviews=self.reviews,reading=self.reading,
                    status="blocked" if failed else "quote" if quote else "approved")
        if failed:
            gap = report.get("error")=="missing_predecessor"
            team["failure"] = dict(stage="missing_predecessor" if gap else self.stage,blocked=gap,
                                  cause="missing_predecessor" if gap else (self.cause or "input"),
                                  review_codes=[i["code"] for r in self.reviews for i in r["issues"]])
        report["orchestration"] = dict(schema="dispatch.v1",team=team,planner="local" if quote else self.planner,
             trigger=req["trigger_id"],policy=req["policy"]["id"],limit=0 if quote else self.cfg["calls_per_filing"],
             steps=[dict(action=e["job"],source=e["source"],role=e["role"]) for e in self.events])
        report["trace"].append(dict(tool="master",receipt=digest(report["orchestration"])))
