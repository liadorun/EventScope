"""Shared workspace for one filing. Roles exchange evidence, not approval tokens."""
from copy import deepcopy

from common.bridge import digest, require
from ..learning.library import Library, reference
from ..research.scenarios import calculate
from ..client import FULL_WIRE_BYTES
from .agents import AgentTeam, for_model
from .cooperation_prompts import PROMPTS
from .filing import draft_report, facts, indices
from .follow_up import add_evidence, words
from .history import display_summary, research_record, role_history, wire_size


def cooperative_catalog():
    definitions = {
        "master": ("Master 协调", "规划问题和交接顺序，协助解决分歧", "本期任务和前情", "分工方案", ["route","decide"]),
        "data": ("公告解读", "从原文还原事实、条件和例外", "本期原段", "事实和来源", ["read","inspect"]),
        "case": ("案例学习", "自主检索原书，比较机制与局限", "事实和书籍目录", "有出处的类比及待查问题",
                 ["query","retrieve","compare","reuse"]),
        "tracking": ("持续跟踪", "对照原判，记录新证据并按需复盘", "本期公告及历史", "判断变化、复盘",
                     ["assess","compare","reflect","commit"]),
        "research": ("投研分析", "吸收或质疑已有成果，独立撰稿", "原文和各方成果", "研究报告", ["draft","revise"]),
        "review": ("审稿核查", "对照报告与原始材料，指出实质误导", "送审版本和原文", "通过或退回", ["inspect"]),
    }
    return {key:dict(name=name, instruction=purpose, inputs=inputs, outputs=outputs,
                     tools=tools+["consult","advice","lookup","request","respond"])
            for key,(name,purpose,inputs,outputs,tools) in definitions.items()}


def colleague_copy(out):
    """Keep optional method suggestions in the internal study record."""
    if isinstance(out, dict):
        out = {k:v for k,v in out.items() if k!="method_suggestion"}
        if isinstance(out.get("recap"),dict):
            out["recap"] = {k:v for k,v in out["recap"].items() if k!="method_suggestion"}
    return out


def shared_notes(events):
    """A projection of actual contributions. Retain originals separately for audit."""
    notes = []
    for e in events:
        if e["status"]!="ok" or e["job"] in ("route","read","commit"):
            continue
        item = dict(id=e["id"], role=e["role"], job=e["job"], plan=e["round"])
        for field in ("task","asked_by","in_reply_to"):
            if field in e["inputs"]:
                item[field] = e["inputs"][field]
        item["result"] = colleague_copy(e["output"])
        notes.append(item)
    return notes


def case_brief(analysis):
    """Pass the analyst's advice and source locations. Keep per-page commentary in the case file."""
    brief = {k:analysis[k] for k in ("document","summary","basis_updated_in") if k in analysis}
    if analysis.get("follow_up"):
        brief["follow_up_document"] = analysis.get("follow_up_document")
        brief["follow_up"] = [{k:item[k] for k in ("question","summary","basis_updated_in") if k in item}
                              for item in analysis["follow_up"] if isinstance(item,dict)]
    refs = analysis.get("references")
    if isinstance(refs,list):
        brief["references"] = [{k:r[k] for k in ("id","pages","located") if k in r}
                               for r in refs if isinstance(r,dict)]
    return brief


def handoffs(events, agent, *, has_facts=False, application=None):
    """Select the current contributions. Full work, including replaced copies, stays in events."""
    if agent in ("review","data"):
        return []
    if agent == "master":
        return shared_notes(events)
    recipient = "case" if agent == "search" else agent
    latest = {}
    for note in shared_notes(events):
        role, job = note["role"], note["job"]
        if role == "data" and job == "inspect" and not has_facts:
            latest[role] = note
        elif agent == "case" and job in ("query","retrieve"):
            latest[note["id"]] = note
        elif role != recipient and job in ("compare","reflect","reuse"):
            # Forward the parts written for colleagues, not scratch calculations or search logs.
            result = note["result"]
            if role == "case":
                handoff = case_brief(application or result)
            else:
                handoff = {k:result[k] for k in ("summary","sources") if k in result}
                event = events[note["id"]-1]
                if event.get("recap"):
                    handoff["recap"] = event["recap"]
            latest[role] = dict(note, result=handoff)
    return sorted(latest.values(), key=lambda note:note["id"])


def verify_cooperation(report):
    """Verify the automatic handoff without inventing a Master publish action."""
    team = report["orchestration"]["team"]
    checked = [e["output"] for e in team["events"]
               if e["role"]=="review" and e["job"]=="inspect" and e["status"]=="ok"]
    drafts = team["submissions"]
    require(checked==team["reviews"] and len(checked)==len(drafts) and
            all(v["draft"]==digest(d) for v,d in zip(checked,drafts)), "审稿与送审版本不符")
    if team["status"]=="approved":
        require(checked and checked[-1]["decision"]=="pass", "没有通过审稿的交付版本")
        entry = report["memory"]["history"][-1]
        last = drafts[-1]
        body = display_summary(last,last["recap"])
        require(report["summary"]==body and report["terms"]==last["terms"] and
                report["category"]==last["category"] and report["changes"]==last["changes"] and
                entry["view"]==last["summary"] and entry["terms"]==last["terms"] and
                entry["recap"]==last["recap"] and entry["document"]==report["trigger_id"],
                "交付稿与记忆不符")


class CooperativeTeam(AgentTeam):
    workflow = "v5.1"
    planner = "model"
    prompts = PROMPTS
    catalog = staticmethod(cooperative_catalog)
    method_roles = ("case",)
    memory_roles = ("master","data","tracking","research","review","case")
    supplement_roles = ("master","research")

    def history_for(self, agent, entries, available):
        return role_history(agent, entries, self.archive, available)

    def dispatch_info(self, agent, revision):
        role = {"select":"data","search":"case"}.get(agent,agent)
        if agent=="select":
            job,reason = "read","超长材料由模型选择原段"
        else:
            job,reason = "respond",self.task
        return role,job,reason,1,f"v5_{agent}_{len(self.log)+1}"

    def case_state(self):
        """The same dated advice is available to revising authors and the next coordinator."""
        if self.application and self.case_consultations:
            return dict(self.application, follow_up=self.case_consultations, follow_up_document=self.doc["id"])
        return self.application

    def send(self, agent, task, payload):
        """Record exactly which work was attached, including JSON repair attempts."""
        self.task = task
        message = dict(task=task, archive=self.directory, remaining=self.remaining()-1, **payload)
        if payload.get("mode")=="advice":
            message["deliverable"] = "本次只回答同事的具体问题。用 summary 交还依据与局限。"
        # A direct answer is already attached to the caller. Do not repeat it as a second opinion.
        brief = self.application if message.get("reply",{}).get("role")=="case" else self.case_state()
        notes = handoffs(self.events, agent, has_facts="facts" in message, application=brief)
        if agent=="master" and payload.get("coordination"):
            # This packet has both sides of the dispute. Avoid redisplaying earlier drafts as new votes.
            notes = [n for n in notes if n["job"] in ("compare","reflect","reuse")]
        message["workspace"] = notes
        # In an unusually long thread, omit older whole entries, recording the gap.
        room = FULL_WIRE_BYTES - wire_size([self.context,self.prompts[agent],message,
                                             self.card,self.supplement]) - 4096
        earlier = list(message.get("earlier_replies", []))
        while room < 0 and earlier:
            room += wire_size(earlier.pop(0))
            message["earlier_replies_incomplete"] = True
            message["earlier_replies"] = earlier
        omitted = []
        while room < 0 and notes:
            old = notes.pop(0)
            omitted.append(old["id"])
            room += wire_size(old)
        if omitted:
            message["omitted_work"] = omitted
        access = dict(entries=[n["id"] for n in notes],omitted=omitted,remaining=message["remaining"])
        access["attachments"] = [key for key in ("facts","draft","submitted_draft","prior_draft","prior_recap",
                                  "prior_reading","prior_tracking","revision","reply","earlier_replies","previous_case",
                                  "feedback","coordination")
                                 if message.get(key) is not None]
        access["fields"] = {str(n["id"]):list(n["result"]) for n in notes
                            if isinstance(n["result"],dict)}
        start = len(self.events)
        try:
            answer = self.ask(agent,message)
        finally:
            for event in self.events[start:]:
                event["inputs"].update(task=task, work_access=access, plan=self.round)
                for k in ("asked_by","in_reply_to","mode"):
                    if k in payload:
                        event["inputs"][k] = payload[k]
        return answer

    def finish_turn(self, job, result):
        self.events[-1]["job"] = job
        self.complete(result)
        return self.events[-1]["id"]

    def remaining(self):
        return self.cfg["calls_per_filing"]-len(self.log)

    def lookup(self, role, request):
        key = words(request.get("document"))
        doc = self.archive.get(key)
        if key==self.doc["id"] and not request.get("record"):
            doc = self.doc
        if not doc:
            return dict(notice="请从当前可见目录选择资料。")
        result = dict(document=key,as_of=doc["available_at"])
        if request.get("record"):
            history = (self.old or {}).get("memory",{}).get("history",[])
            result["record"] = next((research_record(r) for r in history if r["document"]==key),None)
            if not result["record"]:
                result["notice"] = "此条材料没有独立研究记录。可关闭 record 调取原始材料。"
        elif doc["kind"]=="quote":
            result.update(price=doc["price"],unit=doc["unit"])
        else:
            lines = dict(enumerate(doc["passages"]))
            refs = indices(request["paragraphs"],lines,key) if "paragraphs" in request else list(lines)
            if not refs:
                result["notice"] = "未定位到请求的段落。请核对公告编号和原段号。"
            result["passages"] = {i:lines[i] for i in refs if key!=self.doc["id"] or i not in self.passages}
        if wire_size([result,self.context]) > FULL_WIRE_BYTES-18000:
            return dict(notice="请指定需要补读的原段号。")
        if key==self.doc["id"]:
            self.passages.update(result.pop("passages",{}))
            self.reading.update(opened=sorted(self.passages),unread=len(doc["passages"])-len(self.passages))
            result["opened"] = self.reading["opened"]
        self.record(role,"lookup","从当时可见材料调取原文或研究",
                    dict(document=key),result)
        return result

    def converse(self, role, job, task, *, retrieved=None, **payload):
        """Pause a caller for a peer or a document, then resume the exact same task."""
        while True:
            result = self.send(role,task,payload)
            action = words(result.get("action")).lower()
            if action in ("lookup","consult") and "reply" in payload:
                payload.setdefault("earlier_replies",[]).append(payload.pop("reply"))
            if action=="lookup":
                self.finish_turn("request",result)
                payload["reply"] = self.lookup(role,result)
            elif action=="consult":
                request_id = self.finish_turn("consult",result)
                target = words(result.get("target")).lower()
                question = words(result.get("question")) or words(result.get("reason"))
                if target==role or target not in ("data","case","tracking","research","master") or not question:
                    payload["reply"] = dict(notice="请说明要向哪位同事咨询什么问题，或直接完成研究。")
                    continue
                info = dict(asked_by=role,in_reply_to=request_id,question=question,mode="advice")
                if role=="review" and target=="research":
                    info["submitted_draft"] = payload["draft"]
                if target=="data" and hasattr(self,"finding"):
                    info["prior_reading"] = for_model(self.finding)
                if target=="tracking" and self.tracking_note:
                    info["prior_tracking"] = self.tracking_note
                    if self.recap:
                        info["prior_recap"] = self.recap
                answer = (self.study_case(question,**info) if target=="case"
                          else self.converse(target,"advice",question,**info))
                if target=="case":
                    answer = case_brief(answer)
                payload["reply"] = dict(role=target,request=request_id,question=question,answer=colleague_copy(answer))
            elif role=="case" and action=="search":
                self.finish_turn("query",result)
                earlier = payload["book_hits"] + payload.get("earlier_book_hits",[])
                payload.update(self.search(result,retrieved,earlier))
            else:
                if job=="inspect" and role=="review":
                    return result  # Install the verdict only once tied to a particular draft.
                if job=="advice":
                    require(words(result.get("summary")), "咨询没有收到答复")
                self.finish_turn(job,result)
                return result

    def search(self, request, retrieved, earlier=()):
        query = words(request.get("query")) or words(request.get("event_type"))
        ids = request.get("open_ids") or []
        if isinstance(ids,str):
            ids = [ids]
        hits = self.library.retrieve(query,ids if isinstance(ids,list) else [])
        # Bound only transport. A hit must refer to the same text the model actually saw.
        selected = []
        room = FULL_WIRE_BYTES - wire_size(self.context) - 24000
        for hit in hits:
            if wire_size(hit) > room:
                # For an unusually large document, retain a whole page window around the match.
                text = list(hit["text"])
                focus = hit["match_page"]
                while text and wire_size(text)+1024 > room:
                    left,right = focus-text[0]["page"],text[-1]["page"]-focus
                    text.pop(0 if left>right else -1)
                if not text:
                    continue
                hit = dict(hit,complete=False,text=text,pages=[p["page"] for p in text],sha256=digest(text))
            selected.append(hit)
            room -= wire_size(hit)
        refs = [reference(h) for h in selected]
        self.record("case","retrieve","从本地原书索引提取相关案例和上下文",
                    dict(query=query,open_ids=ids),
                    dict(hits=refs,omitted=[h["id"] for h in hits if h["id"] not in {s["id"] for s in selected}]))
        retrieved.extend(refs)
        # Preserve context across refinements, without copying private pages to team notes.
        kept = []
        known = {(h["id"],h["sha256"]) for h in selected}
        for hit in earlier:
            identity = (hit["id"],hit["sha256"])
            if identity not in known and wire_size(hit)<=room:
                kept.append(hit)
                known.add(identity)
                room -= wire_size(hit)
        return dict(search=request,book_hits=selected,earlier_book_hits=kept,
                    omitted_sections=self.events[-1]["output"]["omitted"])

    def study_case(self, task, **context):
        available = [] if context else self.references
        data = dict(facts=for_model(self.finding)) if hasattr(self,"finding") else {}
        if context and self.application:
            data["previous_case"] = case_brief(self.case_state())
        request = self.send("search",task,dict(catalog=self.library.catalog,mode="query",
                                             question=context.get("question",task),**data))
        self.finish_turn("query",request)
        result = self.converse("case","advice" if context else "compare",task,
                               retrieved=available,**self.search(request,available),**data,**context)
        require(words(result.get("summary")), "案例员未给出分析或不适用说明")
        cited = result.get("references")
        self.events[-1]["submitted"] = deepcopy(result)
        # Page membership is an audit aid. The model judges what the page supports.
        for item in cited if isinstance(cited,list) else []:
            if isinstance(item,dict):
                pages = item.get("pages")
                read_pages = {p for hit in available if hit["id"]==item.get("id") for p in hit["pages"]}
                item["located"] = bool(isinstance(pages,list) and pages and
                                       all(type(p) is int and p in read_pages for p in pages))
        self.events[-1]["output"] = deepcopy(result)
        if context:
            self.case_consultations.append(dict(question=task,summary=result["summary"],
                                                references=cited,retrieved=available))
        return result

    def interpret(self, reading):
        return facts(self.req,reading,self.passages)

    def read_facts(self, revision=None):
        task = self.tasks.get("data","核实本次披露、附带条件和关键证据。")
        prior = dict(prior_reading=for_model(self.finding)) if revision else {}
        reading = self.converse("data","inspect",task,revision=revision,**prior)
        self.events[-1]["submitted"] = deepcopy(reading)
        self.finding = self.interpret(reading)
        if revision:
            # The old analogy remains available, with its timing relative to the correction.
            if self.application:
                self.application["basis_updated_in"] = self.doc["id"]
            for advice in self.case_consultations:
                advice["basis_updated_in"] = self.doc["id"]
        self.events[-1]["facts"] = for_model(self.finding)
        self.calculation = (calculate(self.req,self.finding["terms"])
                            if self.cfg["show_spread"] and "candidate" in self.finding["category_options"]
                            else None)
        self.record("tracking","assess","按本期条款试算，有缺口时保留未知",{},
                    dict(changes=self.finding["changes"],scenario=self.calculation))

    def track(self, revision=None):
        reflect = (self.finding["category"]=="closed" or self.finding["request_recap"]
                   or self.doc["id"] in self.cfg["recap_ids"] or bool(revision and self.recap))
        self.recap_requested = reflect
        task = self.tasks.get("tracking","对照历史研究，指出新证据的作用和仍待解决的问题。")
        prior = dict(prior_recap=self.recap) if revision and self.recap else {}
        update = self.converse("tracking","reflect" if reflect else "compare",task,
                               reflect=reflect,revision=revision,facts=for_model(self.finding),**prior)
        require(words(update.get("summary")), "缺少跟踪意见")
        self.tracking_note = update["summary"]
        recap = update.get("recap")
        if isinstance(recap,str):
            recap = dict(summary=recap,sources=update.get("sources"))
        # Internal notes may contain questions for colleagues. Only an explicit recap is public.
        if not isinstance(recap,dict) or not words(recap.get("summary")):
            recap = None
        self.events[-1]["inputs"]["recap_requested"] = reflect
        self.recap = None
        if recap:
            self.recap = dict(summary=recap["summary"],
                              sources=indices(recap.get("sources"),self.passages,self.doc["id"]))
            self.events[-1]["recap"] = deepcopy(self.recap)
        suggestion = words(update.get("method_suggestion") or (recap or {}).get("method_suggestion"))
        self.events[-1]["method_suggestion"] = suggestion or None

    def review(self, submission, revision):
        # Keep the coordinator's expectations with the authors, outside the first-hand check.
        task = "请独立对照公告原文核查这份送审稿与公开复盘。"
        reply = self.converse("review","inspect",task,draft=submission,revision=revision,
                              calculation=self.calculation,focus=self.cfg["review_focus"])
        decision = words(reply.get("decision")).lower()
        reason = words(reply.get("reason"))
        require(decision in ("pass","return") and reason, "缺少明确审稿决定或依据")
        approved = decision=="pass"
        target = words(reply.get("target"))
        if target not in ("data","tracking","research"):
            target = "research"
        review = dict(decision=decision,reason=reason,checked_by="model",draft=digest(submission),
                      sources=indices(reply.get("sources"),self.passages,self.doc["id"]),
                      target=None if approved else target,
                      issues=[] if approved else [dict(code="review",reason=reason)])
        if approved and words(reply.get("caveat")):
            review["caveat"] = words(reply["caveat"])
        self.events[-1]["submitted"] = deepcopy(reply)
        self.finish_turn("inspect",review)
        self.submissions.append(deepcopy(submission))
        self.reviews.append(review)
        return review

    def write_and_review(self):
        revision = None
        while True:
            task = self.tasks.get("research","结合原文、案例及跟踪意见，自主形成可交付的研究。")
            context = dict(recap_requested=self.recap_requested)
            if "review" in self.tasks:
                context["check_question"] = self.tasks["review"]
            if revision:
                context["prior_draft"] = self.submissions[-1]
            draft = self.converse("research","revise" if revision else "draft",task,
                                   facts=for_model(self.finding),calculation=self.calculation,revision=revision,
                                   **context)
            # Keep format diagnostics in the review workspace, not in the investor's data gaps.
            report = draft_report(self.req,dict(self.finding,unresolved=[]),draft,self.passages)
            if self.recap:
                add_evidence(report,self.doc["id"],[self.recap],self.passages,field="recap")
            submission = dict(for_model(report),recap=self.recap,unresolved=self.finding["unresolved"],
                              proposed_category=draft.get("category"),submitted_sources=draft.get("sources"))
            submission.pop("event_description")  # Internal data-agent interpretation, not public text.
            verdict = self.review(submission,revision)
            if verdict["decision"]=="pass":
                if verdict.get("caveat"):
                    report["risks"].append("审稿保留意见　"+verdict["caveat"])
                    add_evidence(report,self.doc["id"],[verdict],self.passages,field="review")
                report["case_memory"] = self.case_state()
                return report
            self.round += 1
            revision = verdict
            if verdict["target"]=="data":
                self.read_facts(verdict)
                self.track(verdict)
            elif verdict["target"]=="tracking":
                self.track(verdict)

    def open_filing(self, req, doc, tools, log, key, library=None):
        self.req,self.doc,self.log,self.key = req,doc,log,key
        self.old = req["previous"]
        self.archive = {d["id"]:d for d in req["visible"][:-1]}
        self.directory = [dict(document=k,kind=d["kind"],as_of=d["available_at"],
                               paragraphs=len(d.get("passages",[]))) for k,d in self.archive.items()]
        self.supplement = req["policy"]["instruction"]
        self.card = self.analyst.pack["card"]
        self.context = dict(as_of=req["as_of"],ticker=doc["ticker"],document=doc["id"])
        self.library = library or Library.local()
        self.application = None
        self.tracking_note = None
        self.references = []
        self.case_consultations = []
        self.passages = {}
        self.passages = self.read()
        self.context.update(passages=self.passages,coverage=self.reading)
        tools.trace.append(dict(tool="read",id=doc["id"],indices=list(self.passages),**self.reading))
        history = (self.old or {}).get("memory",{}).get("history",[])
        return next((h["case_memory"] for h in reversed(history) if h.get("case_memory")),None)

    def make_plan(self, previous_case):
        plan = self.converse("master","decide","根据本次披露与前情设计研究分工。",
                             previous_case=case_brief(previous_case) if previous_case else None)
        self.tasks = {}
        tasks = plan.get("tasks")
        for entry in tasks if isinstance(tasks,list) else []:
            if isinstance(entry,dict) and words(entry.get("task")):
                role = words(entry.get("role"))
                self.tasks[role] = "\n".join(filter(None,[self.tasks.get(role),entry["task"]]))
        require(self.tasks or words(plan.get("reason")), "未收到研究计划")
        return plan

    def case_assignment(self, plan, previous_case):
        if plan.get("case_mode")=="reuse" and previous_case:
            self.application = deepcopy(previous_case)
            self.record("case","reuse","按计划复用本交易前期的案例分析",
                        dict(reason=plan.get("reason")),self.application)
        else:
            task = self.tasks.get("case","查找有价值的类比及适用边界。")
            advice = self.study_case(task)
            self.application = dict(document=self.doc["id"],summary=advice["summary"],
                                    references=advice.get("references",[]),
                                    retrieved=list(self.references))

    def investigate(self, req, doc, tools, log, key):
        previous_case = self.open_filing(req,doc,tools,log,key)
        plan = self.make_plan(previous_case)
        self.read_facts()
        order = dict.fromkeys([*self.tasks,"case","tracking"])
        for role in order:
            if role=="tracking":
                self.track()
            elif role=="case":
                self.case_assignment(plan,previous_case)
        return self.write_and_review()
