"""Master writes the actual submission. A filing's notebook is a view of its event log."""
from common.bridge import digest
from .autonomous import ResearchMaster, autonomous_catalog
from .follow_up import words
from .lead_prompts import PROMPTS


def lead_catalog():
    roles = autonomous_catalog()
    roles["master"].update(name="投研负责人",instruction="自主规划、比较发现、撰写报告并决定送审与发布。",
                           inputs="原文、历史、方法卡、本期工作记录和主管意见",
                           outputs="决策、研究报告或修订稿",
                           tools=["route","decide","lookup","read","compose","revise"])
    roles["research"].update(instruction="独立研究委托问题，提出证据、反面解释与新线索。",
                             inputs="原文、前情、任务、案例方法和自己的既有发现",
                             outputs="研究发现、证据及适用边界",tools=["investigate"])
    roles["review"].update(inputs="先看原文与前情，再对照 Master 稿件和各项发现")
    return roles


def notebook(events):
    """Keep questions beside actual results. Never infer success, agreement or novelty from prose."""
    entries = []
    for event in events:
        role,job,inputs = event["role"],event["job"],event["inputs"]
        item = dict(id=event["id"],plan=inputs.get("plan"),role=role,job=job)
        if inputs.get("task"):
            item["task"] = inputs["task"]
        result = event["output"]
        if "incomplete" in event:
            item["incomplete"] = event["incomplete"]["reason"]
        elif event["status"]!="ok":
            continue
        elif job=="decide":
            # Preserve the model's own notes. The executed task texts are on the responses.
            item.update({k:result[k] for k in ("action","reason","note","brief") if k in result})
        elif role in ("research","check","recap"):
            item["result"] = {k:v for k,v in result.items() if k not in ("submitted_sources","method_suggestion")}
        elif job=="lookup":
            item["result"] = result
        elif role=="master" and job in ("compose","revise"):
            item["version"] = event["version"]
        elif job=="inspect" and role=="review":
            item.update(decision=result["decision"],reason=result["reason"],version=result["draft"])
        else:
            continue
        entries.append(item)
    return entries


class LeadAuthor(ResearchMaster):
    workflow = "v4.1"
    prompts = PROMPTS
    catalog = staticmethod(lead_catalog)
    review_actions = ("submit","review")
    method_roles = ResearchMaster.method_roles + ("author",)
    supplement_roles = ResearchMaster.supplement_roles + ("author",)
    memory_roles = ResearchMaster.memory_roles + ("author",)

    def dispatch_info(self, agent, revision):
        if agent=="author":
            role,job,reason = "master","revise" if self.draft else "compose","负责人整合研究并亲自撰稿"
        elif agent=="research":
            role,job,reason = "research","investigate","围绕问题独立研究并交回发现"
        else:
            role,job,reason,_,_ = super().dispatch_info(agent,revision)
        return role,job,reason,1,f"v41_{agent}_{len(self.log)+1}"

    def workspace(self):
        # Previous periods enter independently via approved history. No other filing shares this log.
        draft = self.submission()
        if draft and draft.get("recap"):
            draft["recap"] = {k:v for k,v in draft["recap"].items() if k!="method_suggestion"}
        return dict(archive=self.directory,lookups=self.lookups,prior_calculation=self.prior,
                    notebook=notebook(self.events),draft=draft,calculation=self.scenario,
                    explicit_recap=self.explicit,approved_current=self.approved is not None,
                    blind=self.blind,reviews=self.reviews,unfinished=self.unfinished,notice=self.notice)

    def response(self, role, payload):
        # The receipts identify what each colleague could see, without copying all notes again.
        index = len(self.events)
        work = next((payload[k] for k in ("notebook","own_work","notes") if k in payload),[])
        access = dict(entries=[e["id"] for e in work],remaining=payload.get("remaining"))
        try:
            return super().response(role,payload)
        finally:
            for event in self.events[index:]:
                event["inputs"]["work_access"] = access

    def decide(self):
        board = self.workspace()
        # Inform, don't route: a prior blind reading remains valid for the same filing.
        review_cost = 2 + int(self.blind is None)
        board.update(remaining=self.remaining()-1,
                     costs=dict(submit=1+review_cost,review=review_cost+int(self.report is None),lookup=0,
                                specialist=1,next_decision=1),
                     question=("根据最新回复，哪些判断有了变化？下一步怎样最有助于投资者？"
                               if self.plans else "本期最值得投资者了解什么？请自主选择研究路径。"))
        decision = self.response("master",board)
        self.complete(decision)
        self.notice = None
        self.plans.append(decision)
        return decision

    def independent_packet(self, role):
        # Separate perspectives: no peer conclusions, draft or planner notes in a specialist request.
        own = [entry for entry in notebook(self.events) if entry["role"]==role]
        packet = dict(task=self.task,lookups=self.lookups,own_work=own)
        if role=="research":
            packet["prior_calculation"] = self.prior
        return packet

    def research(self):
        self.independent("research")

    def contribution(self, role, answer):
        note = super().contribution(role,answer)
        # Preserve extra analysis (e.g. alternative estimates) as internal observations only.
        if role in ("research","check"):
            return dict(answer,**note)
        return note

    def lookup(self, task):
        super().lookup(task)
        if not self.notice:
            self.approved = None

    def send_for_review(self, plan):
        if self.explicit and not self.recap:
            self.notice = "本期有明确的复盘请求，请先委派复盘。"
            return
        if words(plan.get("action")).lower()=="submit" or self.report is None:
            self.approved = None
            packet = self.workspace()
            packet["brief"] = plan.get("brief") or plan.get("reason")
            if "author" in self.unfinished:
                packet["incomplete_draft"] = self.unfinished["author"]
            draft = self.response("author",packet)
            event = self.events[-1]
            if not self.install_draft("author",draft):
                return
            event["version"] = digest(self.submission())
        self.inspect()

    def review_packet(self, submitted):
        # The blind pass has already happened without any of these notes.
        notes = [item for item in notebook(self.events) if item["role"] in ("research","check","recap")]
        return dict(blind=self.blind,draft=submitted,notes=notes,lookups=self.lookups,
                    prior_reviews=self.reviews,calculation=self.scenario,focus=self.cfg["review_focus"])
