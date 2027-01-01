"""Six roles with independent review, author replies and bounded Master coordination."""
from copy import deepcopy

from common.bridge import digest, require
from ..client import ModelError
from ..learning.run import store
from ..learning.library import Library
from ..research.channel import MissingReplay
from .agents import for_model
from .cooperation import CooperativeTeam, cooperative_catalog
from .delivery_prompts import PROMPTS
from .disclosure import basis, opinion, positions, references
from .filing import draft_report, facts, strings
from .follow_up import add_evidence, rows, words


def facilitated_catalog():
    roles = cooperative_catalog()
    roles["master"]["tools"].append("coordinate")
    roles["master"].update(outputs="研究计划、补查委托与分歧说明")
    roles["research"].update(outputs="独立研究稿和对核查意见的回应")
    roles["review"].update(outputs="核查范围、争点及原文依据")
    return roles


class FacilitatedTeam(CooperativeTeam):
    workflow = "v6.0"
    prompts = PROMPTS
    catalog = staticmethod(facilitated_catalog)

    def __init__(self, analyst):
        super().__init__(analyst)
        self.drafts = []
        self.gaps = []
        self.checkpoints = []
        self.updated = set()
        self.reading_hold = set()
        self.source_reading = {}
        self.coordination = {}
        self.reserve = self.depth = 0
        self.recap_requested = False
        self.tasks = {}

    def dispatch_info(self, agent, revision):
        role,job,reason,_,name = super().dispatch_info(agent,revision)
        # A nested consultation also needs a turn to return to the requesting colleague.
        protected = self.reserve + max(0,self.depth-1)
        self.analyst.channel.reserve_for_later = protected
        return role,job,reason,1+protected,name.replace("v5_","v6_",1)

    def converse(self, *args, **kwargs):
        self.depth += 1
        try:
            return super().converse(*args,**kwargs)
        finally:
            self.depth -= 1

    def send(self, agent, task, payload):
        room = self.remaining()-self.reserve-max(0,self.depth-1)
        payload = dict(payload,available_after_this=max(0,room-1))
        return super().send(agent,task,payload)

    def step(self, title, reserve, work):
        """Recover only interrupted model work. Never relabel a missing replay as research."""
        self.reserve = reserve
        start = len(self.events)
        try:
            result = work()
        except MissingReplay:
            raise
        except (ModelError,TimeoutError,ValueError) as exc:
            if isinstance(exc,ModelError) and not self.log and not self.analyst.channel.mock:
                raise
            reason = ("budget" if self.remaining()<=reserve or self.cause=="insufficient_budget" else
                      "model" if isinstance(exc,(ModelError,TimeoutError)) else "incomplete")
            self.gaps.append(dict(step=title,reason=reason))
            if len(self.events)>start and self.events[-1]["status"]=="ok":
                self.events[-1]["incomplete"] = dict(reason=reason)
            return None
        finally:
            self.analyst.channel.reserve_for_later = 0
        point = dict(step=title,event=len(self.events),attempts=len(self.log),drafts=len(self.drafts))
        self.checkpoints.append(point)
        if self.analyst.channel.live:
            # A private, atomic working copy. Official memory is committed once, after delivery.
            store(self.analyst.channel.folder/("work-"+self.key+".json"),
                  dict(trigger=self.doc["id"],as_of=self.req["as_of"],checkpoints=self.checkpoints,
                       events=self.events,drafts=self.drafts,reviews=self.reviews,gaps=self.gaps))
        return result if result is not None else True

    def investigate(self, req, doc, tools, log, key):
        library = Library.local()  # Index integrity is a prerequisite, outside model recovery.
        previous = self.step("读取公告",7,lambda:self.open_filing(req,doc,tools,log,key,library) or {})
        if previous is None:
            return self.deliver()
        previous = previous or None
        plan = self.step("规划分工",6,lambda:self.make_plan(previous)) or {}
        if not self.step("解读原文",5,self.read_facts):
            return self.deliver()
        order = [role for role in dict.fromkeys([*self.tasks,"case","tracking"])
                 if role in ("case","tracking")]
        roles = {"case":("案例学习",0 if plan.get("case_mode")=="reuse" and previous else 2,
                         lambda:self.case_assignment(plan,previous)),
                 "tracking":("持续跟踪",1,self.track)}
        for i,role in enumerate(order):
            title,_,work = roles[role]
            self.step(title,2+sum(roles[k][1] for k in order[i+1:]),work)
        self.write_and_review()
        return self.deliver()

    def interpret(self, reading):
        finding = super().interpret(reading)
        held = set(strings(reading.get("uncertain_fields"))) & set(finding["terms"])
        # Only the actual completion date has to be in the past. Expected dates may be future.
        when = finding["terms"].get("closed_at")
        if when and when>self.req["as_of"][:10]:
            held.add("closed_at")
            if finding["terms"]["phase"]=="completed":
                held.add("phase")
        self.reading_hold = held
        self.source_reading = reading
        if held:
            updates = {k:v for k,v in (reading.get("updates") or {}).items() if k not in held}
            finding = super().interpret(dict(reading,updates=updates))
            finding["unresolved"].append("仍待原文核实的条款　"+"、".join(sorted(held)))
        return finding

    def compose(self, task, **kwargs):
        draft = self.converse("research","revise" if self.drafts else "draft",task,
                facts=for_model(self.finding),calculation=self.calculation,
                check_question=self.tasks.get("review"),recap_requested=self.recap_requested,**kwargs)
        require(words(draft.get("summary")), "投研正文为空")
        self.drafts.append(deepcopy(draft))
        return draft

    def report_for(self, finding, draft):
        report = draft_report(self.req,finding,draft,self.passages)
        if self.recap:
            add_evidence(report,self.doc["id"],[self.recap],self.passages,field="recap")
        return report

    def inspect(self, draft):
        report = self.report_for(self.finding,draft)
        submission = dict(for_model(report),recap=self.recap,basis=basis(self,draft),
                          unverified=strings(draft.get("unverified")),submitted_sources=references(self,draft.get("sources")))
        submission.pop("event_description")
        reply = self.converse("review","inspect","请独立对照公告核查送审稿与公开复盘，向作者说明依据。",
                              draft=submission,calculation=self.calculation,focus=self.cfg["review_focus"])
        review = opinion(self,reply)
        require(review["reason"] or review["issues"] or review["caveat"],"缺少核查意见")
        review.update(draft=digest(submission),checked_by="model",decision="advisory")
        self.events[-1]["submitted"] = deepcopy(reply)
        self.finish_turn("inspect",review)
        self.reviews.append(review)
        self.submissions.append(deepcopy(submission))
        return review

    def write_and_review(self):
        draft = self.step("投研撰稿",1,lambda:self.compose(self.tasks.get("research","结合原文独立撰稿。")))
        if not draft:
            return
        review = self.step("独立核查",0,lambda:self.inspect(draft))
        if not review or not review["issues"]:
            return
        self.round += 1
        self.step("作者回应",int(self.remaining()>1),lambda:self.compose(
            "逐项对照原文，可更正或解释不同意见。请交回完整研究稿和回应。",
            prior_draft=self.submissions[0],feedback=review["issues"]))
        if any(x["open"] for x in positions(self)):
            self.coordinate()

    def coordinate(self):
        """The Master can consult, request a fresh reading or leave differences open."""
        self.round += 1
        packet = dict(differences=positions(self),draft=self.drafts[-1]["summary"],recap=self.recap,
                      submitted_sources=self.submissions[0]["submitted_sources"])
        if self.drafts[0]["summary"]!=packet["draft"]:
            packet["submitted_text"] = self.drafts[0]["summary"]
        plan = self.step("协调分歧",int(self.remaining()>1),lambda:self.converse(
            "master","coordinate","评估双方证据，决定是否补查，说明仍存分歧对读者的影响。",
            facts=for_model(self.finding),coordination=packet))
        if not plan:
            return
        self.coordination = plan
        tasks = {}
        for entry in rows(plan.get("tasks")):
            role,task = words(entry.get("role")),words(entry.get("task"))
            if role in ("data","tracking","research") and task:
                tasks[role] = "\n".join(filter(None,[tasks.get(role),task]))
        if not tasks:
            return
        self.tasks.update(tasks)
        # Changes are provisional until the author can integrate them with the report.
        previous = self.finding,self.source_reading,self.reading_hold,self.recap
        for role,title,work in (("data","补查条款",self.read_facts),("tracking","补查复盘",self.track)):
            if role in tasks and self.step(title,1,lambda:work(packet["differences"])):
                self.updated.add(role)
        integrated = self.step("补查后整合",0,lambda:self.compose(tasks.get("research","根据补查结果独立更新全文和回应。"),
                  prior_draft=self.drafts[-1],coordination=dict(differences=positions(self),
                  updated=sorted(self.updated),note=words(plan.get("note")))))
        if not integrated:
            self.finding,self.source_reading,self.reading_hold,self.recap = previous
            self.updated.clear()

    def deliver(self):
        """No API, reviewer verdict or Master publish action is needed from here on."""
        differences = positions(self)
        active = [d for d in differences if d["open"]]
        status = ("partial" if not self.drafts else "unreviewed" if not self.reviews else
                  "disputed" if active else "updated" if len(self.drafts)>1 else "delivered")
        finding = getattr(self,"finding",None)
        reading = self.source_reading
        draft = self.drafts[-1] if self.drafts else {}
        held = self.reading_hold.union(strings(draft.get("uncertain_fields")))
        for issue in active:
            held.update(issue["fields"])
        held &= set((finding or {}).get("terms",{}))
        if not draft:
            draft = dict(summary=(finding or {}).get("event","已记录当期公告，尚无可用解读。请查阅原文。"))
            held.update(change["key"] for change in (finding or {}).get("changes",[]))
        if not finding or held or not self.drafts:
            updates = {k:v for k,v in (reading.get("updates") or {}).items() if k not in held}
            finding = facts(self.req,dict(reading,event=reading.get("event",draft["summary"]),
                                          updates=updates,category=reading.get("category","pending")),self.passages)
            if not self.drafts or held.intersection(("phase","offer_usd")):
                # An earlier price must not generate a new spread for a disputed deal.
                finding.update(category="pending",category_options=["pending"])
        report = self.report_for(finding,draft)
        delivery = dict(status=status,as_of=self.req["as_of"],differences=differences,
                        submitted_sources=references(self,self.drafts[0].get("sources")) if self.drafts else [],
                        report_sources=references(self,draft.get("sources")),
                        basis=basis(self,draft),unverified=strings(draft.get("unverified")),
                        held_fields=sorted(held),gaps=self.gaps,note=words(self.coordination.get("note")),
                        caveat=self.reviews[-1]["caveat"] if self.reviews else "")
        # Resolve both sides against the visible archive, including original prior-period wording.
        evidence = [dict(sources=delivery["report_sources"]+delivery["submitted_sources"]),
                    *delivery["basis"],*differences,*(d["response"] for d in differences if d["response"])]
        for item in evidence:
            for ref in item["sources"]:
                key,index = ref["id"],ref.get("index")
                if any(e["id"]==key and e.get("index")==index for e in report["evidence"]):
                    continue
                doc = self.doc if key==self.doc["id"] else self.archive[key]
                quote = doc["price"] if index is None else doc["passages"][index]
                report["evidence"].append(dict(field="basis",id=key,index=index,quote=quote))
        report.update(case_memory=self.case_state(),delivery=delivery)
        return report

    def attach(self, req, report):
        super().attach(req,report)
        if report.get("delivery"):
            team = report["orchestration"]["team"]
            team.update(status=report["delivery"]["status"],checkpoints=self.checkpoints,
                        delivery_sha256=digest(report["delivery"]),final_draft=digest(self.drafts[-1]) if self.drafts else None)
            report["trace"][-1]["receipt"] = digest(report["orchestration"])


def verify_delivery(report):
    team = report["orchestration"]["team"]
    reviews = [e["output"] for e in team["events"] if e["role"]=="review" and
               e["job"]=="inspect" and e["status"]=="ok"]
    require(reviews==team["reviews"] and len(reviews)==len(team["submissions"])<=1 and
            all(r["draft"]==digest(d) for r,d in zip(reviews,team["submissions"])),"核查记录与送审稿不符")
    if team["status"] in ("quote","blocked"):
        return
    delivery = report["delivery"]
    entry = report["memory"]["history"][-1]
    authors = [e["output"] for e in team["events"] if e["role"]=="research" and e["job"] in ("draft","revise")
               and e["status"]=="ok" and words(e["output"].get("summary"))]
    require(team["delivery_sha256"]==digest(delivery) and team["status"]==delivery["status"]
            and entry["delivery"]==delivery and team["final_draft"]==(digest(authors[-1]) if authors else None)
            and (not authors or authors[-1]["summary"]==entry["view"]),"交付内容与工作记录不符")
