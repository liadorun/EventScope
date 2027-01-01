"""Role context for open research. A downstream export never becomes research evidence."""

from copy import deepcopy

from ..workflow_base.records import text, strings, rows, items
from ..workflow_base.workspace import Workspace as BaseWorkspace
from . import messages, receipt
from .prompts import instructions


def past_entry(entry):
    # The cash experiment is downstream. Do not feed its labels into the next decision.
    return {
        k: entry[k]
        for k in (
            "document",
            "as_of",
            "event",
            "observations",
            "view",
            "risks",
            "missing",
            "next_checks",
            "recap",
            "opened",
            "updates",
            "tracking_note",
            "notes",
            "prior_opinions",
            "refs",
            "proposed_updates",
        )
        if k in entry
    }


class Workspace(BaseWorkspace):
    stage_prefix = "team_workflow"
    actions = BaseWorkspace.actions + ("calculate",)
    actors = dict(BaseWorkspace.actors, extract="data")
    decode = staticmethod(messages.decode)

    def __init__(self, *args):
        super().__init__(*args)
        self.prompts = instructions(self.cfg)
        self.reserved = int(self.cfg["cash_experiment"])
        self.export_status = "not_requested"
        self.plan = {}

    def remaining(self):
        return super().remaining() - self.reserved

    def decode_turn(self, role, job, raw, info):
        if role == "master" and job == "decide":
            return messages.dispatch(raw, info, require_review=self.cfg.get("review_intake"))
        if role == "review" or job in ("intake", "revise", "coordinate"):
            return receipt.read_handoff(raw, info, inspect=job == "inspect")
        return super().decode_turn(role, job, raw, info)

    def turn(self, role, job, task, reserve, payload):
        if not self.cfg.get("review_intake") or job not in ("coordinate", "intake", "revise"):
            return super().turn(role, job, task, reserve, payload)
        previous = self.prompts[role]
        self.prompts[role] = self.prompts[job]
        try:
            return super().turn(role, job, task, reserve, payload)
        finally:
            self.prompts[role] = previous

    def ask(self, role, job, task, reserve, **data):
        if role == "master" and job == "decide":
            plan = super().ask(role, job, task, reserve, **data)
            # Only a failed dispatch is eligible for one retry. Keep the full
            # reserve for later roles, including writing and independent review.
            if not plan and self.events and self.events[-1]["job"] == "decide" and self.events[-1]["status"] == "failed":
                self.gap("decide", "incomplete_dispatch")
                if self.remaining() > reserve:
                    plan = super().ask(role, job,
                        "上次分工未完整返回。重新提交 tasks 数组，必须有 review。每项单列一个对象，只写一对 role、task。",
                        reserve, compact_dispatch=True)
            if not plan.get("tasks") and self.cfg.get("review_intake"):
                self.gap("decide", "dispatch_defaults")
            return plan
        if not self.cfg.get("review_intake"):
            return super().ask(role, job, task, reserve, **data)
        if role == "master" and job == "coordinate":
            decision = super().ask(role, job, task, reserve, **data)
            if decision and (decision.get("tasks") or not isinstance(decision.get("differences"), list)):
                self.gap("coordinate", "missing_disposition")
                decision = super().ask(role, job, "请只归纳已解决和仍有分歧的意见，交 note、differences。",
                                       reserve, **data)
            # At the final disposition stage the only authorized operation is summarization.
            return {k: decision[k] for k in ("note", "differences") if k in decision}
        if role == "review" and job == "inspect":
            data["review_method"] = self.req["policy"]["instruction"]
            result = super().ask(role, job, task, reserve, **data)
            if not result:
                return result
            self.review_original = deepcopy(self.events[-1]["output"])
            raw = text(self.review_original.get("content"))
            qs = receipt.issues(result)
            self.review_evidence, warning, self.review_checks = receipt.evidence_result(
                result, self.plan, self.archive.opened)
            if warning:
                self.gap("review", "unverified_ack_or_quote")
                # A local warning alone cannot substitute for a missing review.
                if not any(result.get(k) for k in ("reason", "checks", "questions", "issues", "caveat")):
                    return {}
                result["caveat"] = (warning + " " + text(result.get("caveat"))).strip()
            if qs is None:
                original = raw or text(result.get("reason"))
                blocks = receipt.units(original)
                if not blocks:
                    self.gap("review", "unreadable_review")
                    return result
                selection = self.turn("research", "intake", receipt.READ, reserve + 1,
                                      dict(review=original, blocks=blocks))
                try:
                    qs = receipt.receive(blocks, selection)
                except ValueError:
                    self.gap("review", "unconfirmed_intake")
                    result["caveat"] = (text(result.get("caveat")) + " 作者未确认收件，原审稿意见保留待核。").strip()
                    return result
            result.pop("issues", None)
            result["questions"] = qs
            return result
        if role == "research" and job == "revise" and data.get("feedback"):
            data["original_review"] = self.review_original
            linked = [i for q in data["feedback"] for i in items(q.get("sources")) if type(i) is int]
            data["source_paragraphs"] = {i:self.archive.opened[i] for i in linked if i in self.archive.opened}
            result = super().ask(role, job, task, reserve, **data)
            if result and not receipt.answered(result, data["feedback"]):
                # Send the complete original back for a single explicit clarification.
                self.gap("revise", "incomplete_receipt")
                clarification = dict(data, prior_reply=self.events[-1]["output"])
                result = super().ask(role, job,
                    "上一次回复没有逐条回执。核对 feedback，每个 issue 恰好回应一次，给 position 与 reason。"
                    "需要改稿请在同一 JSON 的 content 内交完整正文。", reserve, **clarification)
                if not receipt.answered(result, data["feedback"]):
                    self.gap("revise", "unresolved_receipt")
            return result
        return super().ask(role, job, task, reserve, **data)

    def interpret(self, role, job, result):
        if self.cfg.get("review_intake"):
            if job == "intake":
                return {k: result.get(k) for k in ("state", "open", "closed")}
        reply = messages.interpret(role, job, result, self.archive.problems, self.actions)
        if job == "decide" and reply and not reply.get("action"):
            self.plan = reply
        return reply

    def calculate(self, role, request):
        args = {k: request.get(k) for k in ("op", "a", "b")}
        answer = messages.arithmetic(args)
        self.record(role, "calculate", answer, args)
        return answer

    def previous(self, role):
        state = self.old.get("memory") or {}
        history = []
        for entry in reversed(state.get("history", [])):
            row = past_entry(entry)
            if role == "master":
                row["case"] = entry.get("case_memory")
            history.append(row)
        return dict(
            history=history,
            latest_note=state.get("latest_note"),
            items=state.get("queue", []) + state.get("active", []),
            unlinked=state.get("unlinked", []),
            interruptions=state.get("interruptions", []),
        )

    def packet(self, role, task, reserve, payload):
        if role == "master" and payload.get("compact_dispatch"):
            # Only the dispatch is requested. Full archival evidence is still sent to the recipients.
            return dict(document=self.doc["id"], as_of=self.req["as_of"], ticker=self.doc["ticker"],
                        task=task, passages=self.archive.opened, method_hint=self.req["policy"]["instruction"],
                        previous=dict(history=[], omitted=[d["id"] for d in self.req["visible"][:-1]],coverage={}))
        extra = {}
        if self.plan and role not in ("master", "extract"):
            extra["plan"] = self.plan
        if role != "select":
            quote = next(
                (doc for doc in reversed(self.req["visible"]) if doc["kind"] == "quote"), None
            )
            if quote:
                extra["quote"] = {
                    k: quote[k] for k in ("id", "available_at", "ticker", "price", "unit")
                }
        return super().packet(role, task, reserve, dict(payload, **extra))

    def lookup(self, request):
        answer = super().lookup(request)
        if "record" in answer:
            row = answer["record"]
            answer = dict(record=dict(past_entry(row), case_memory=row.get("case_memory")))
        return answer

    def research_facts(self):
        return deepcopy(self.reading)

    def author_inputs(self):
        return {}

    def review_inputs(self):
        # The full reading is already shared with review, and with the coordinator.
        return dict(tracking=self.tracking)

    def notes(self):
        reading, tracking = self.reading, self.tracking
        return dict(
            body=text(self.draft.get("summary")),
            event=text(reading.get("event")),
            sources=self.archive.locate(reading.get("sources")),
            tags=strings(reading.get("tags")),
            observations=[
                dict(text=messages.prose(row), sources=self.archive.locate(row.get("sources")))
                for row in rows(reading.get("observations"))
                if messages.prose(row)
            ],
            changes=[
                dict(text=messages.prose(row), sources=self.archive.locate(row.get("sources")))
                for row in rows(tracking.get("changes"))
                if messages.prose(row)
            ],
            note=text(tracking.get("summary")),
        )

    def remember(self, report, state, event):
        # Keep the agent's prose, including reasoning not captured by optional items.
        notes = report["event_research"]
        event["notes"] = deepcopy(notes)
        if notes["note"]:
            state["latest_note"] = dict(
                document=event["document"],
                as_of=event["as_of"],
                text=notes["note"],
                partial=not bool(event["judgment"]),
            )
        if event["judgment"]:
            entry = state["history"][-1]
            entry["notes"] = deepcopy({k: notes[k] for k in ("tags", "changes", "sources")})
            entry["prior_opinions"] = {
                k: deepcopy(report["delivery"][k])
                for k in (
                    "status",
                    "basis",
                    "unverified",
                    "note",
                    "differences",
                    "exchanges",
                    "author_notes",
                    "unmatched_responses",
                    "review_reason",
                    "caveat",
                )
            }
            entry["reading"] = deepcopy(self.reading)
            entry["tracking"] = deepcopy(self.tracking)
            # Legacy priority is an export category, never an investment rating.
            for view in (event["judgment"], state["last_view"]):
                view.pop("priority", None)
