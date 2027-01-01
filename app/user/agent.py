"""Natural language and explicit controls use the same set of operations."""

from copy import deepcopy
import re
from common.bridge import digest, timestamp
from . import memory
from .bundle import FileChoiceNeeded
from .language import Language
from research.unified import for_investor
from archive_view.view import sanitize_text
from .presentation import presentation
from .recording import RecordedInteraction
from .storage import RequestError, LocalStore, required, uid, ensure, workspace
from .timeline import (
    Timeline,
    event_for,
    event_card,
    event_view,
    record_for,
    record_card,
    report_view,
    search,
    subset,
)

PERSONAL = {"preference", "feedback"}
# Chat may request these operations but can never approve its own suggestion.
READ = {"search", "filing", "tracking", "records", "profile", "event", "report", "watch_list"}
SUGGEST = PERSONAL | {
    "research",
    "track",
    "sync",
    "question",
    "annotate",
    "compare",
    "watch_question",
}
EVENT_ACTIONS = {
    "track",
    "history",
    "sync",
    "attach",
    "resume",
    "cancel_batch",
    "dismiss",
    "read_updates",
    "set_ended",
    "compare",
}
PRIVATE_KEYS = {
    "api_key",
    "apikey",
    "password",
    "authorization",
    "token",
    "secret",
    "user_id",
    "as_of",
    "session_id",
    "context",
    "workspace",
    "model",
    "policy",
    "engine",
    "username",
}
PASTED_KEY = re.compile(
    r"(?i)(?:\bsk-[a-z0-9_-]{12,}|\bbearer\s+\S+|(?:api[_ -]?key|密码|密钥|password)\s*[:=：]\s*\S+)"
)


def _display_text(value):
    """An optional model note is display-only. Discard unsafe or non-text notes."""
    if isinstance(value, str) and value.strip() and not PASTED_KEY.search(value):
        return sanitize_text(value)
    return None


def validate_payload(value):
    if isinstance(value, dict):
        ensure(not any(k.lower() in PRIVATE_KEYS for k in value), "身份、凭据和回放时点须由服务端提供。")
        for item in value.values():
            validate_payload(item)
    elif isinstance(value, list):
        for item in value:
            validate_payload(item)
    elif isinstance(value, str):
        ensure(not PASTED_KEY.search(value), "疑似包含凭据。请移除后再发送，密钥仅在账户设置中处理。")


def selection_for(state, data):
    selected = subset(
        data,
        "accession event_id report_id company exchange ciks document_ids include_primary auto_documents "
        "refresh accessions files research_focus research_question watch_id period start_date end_date "
        "forms event_hint terms item_codes",
    )
    if "report_id" in selected:
        r = record_for(state, selected["report_id"])
        ensure(selected.get("event_id", r["event_id"]) == r["event_id"], "所选报告与事件不符。")
        selected["event_id"] = r["event_id"]
    if "event_id" in selected:
        event_for(state, selected["event_id"])
    return selected


def _planning_context(state, selection):
    """The router needs to know what was selected, never the database's random write handles.

    The same version opened in a fresh replay has different IDs. Stable opaque references
    let recorded prompts match that edition. Execution below always uses the real selection.
    """
    context = dict(selection)
    if selection.get("event_id"):
        event = event_for(state, selection["event_id"])
        context["event_id"] = digest([event["start"], [d["id"] for d in event["docs"]]])
        if selection.get("watch_id"):
            item = event.get("watch_questions", {}).get(selection["watch_id"])
            context["watch_id"] = digest(item["text"]) if item else None
    if selection.get("report_id"):
        row = record_for(state, selection["report_id"])
        context["report_id"] = digest([row["accession"], row["origin"], row["frame"]["report"]])
    return context


def issue_proposal(state, request, session, ctx, explanation=None):
    key = uid()
    requires_model = request["action"] not in PERSONAL | {"watch_question", "track", "sync"}
    state["proposals"][session] = dict(
        key=key, revision=state["revision"], at=ctx["as_of"], request=deepcopy(request),
        requires_model=requires_model,
    )
    result = dict(screen="confirm", proposal_id=key, proposal=request, explanation=explanation,
                  requires_model=requires_model)
    if request.get("research_question"):
        result["inquiry_notice"] = "本期报告与个人问题单独处理。核查需独立授权，答复仅本人可见。"
    if request.get("action") == "watch_question" and request.get("op") == "add":
        result["inquiry_notice"] = "只在你确认研究新一期时合并核查，需另有模型授权。可随时停止，不改历史报告。"
    return result


def accessions(request):
    keys = request.get("accessions")
    ensure(
        isinstance(keys, list) and keys and all(isinstance(k, str) and k for k in keys),
        "请选择要核对的公告。",
    )
    return list(dict.fromkeys(keys))


class UserInteractionAgent:
    """Service façade. The host authenticates a user and fixes 数据集 context server-side."""

    def __init__(self, gateway, *, research=None, complete=None, store=None, study=None):
        self.gateway, self.research = gateway, research
        self.language = Language(complete)
        self.store = store or LocalStore()
        self.study = deepcopy(study)

    def __call__(self, *, frame, profile, feedback):
        """Personal annotation hook. Keep personal annotations outside the research record."""
        choices = {}
        for scope in ("profile", "session", "event"):
            choices[scope] = [v for v in profile.get(scope, []) if isinstance(v, str)]
        report = frame["report"]
        text = (report.get("event_research") or {}).get("body") or report["summary"]
        note = self.language.match(choices, sanitize_text(text)) if any(choices.values()) else ""
        return dict(text=sanitize_text(note))

    def handle(self, user_id, request, *, context, session_id, replay="default"):
        """Return a JSON response. Never accept the authenticated identity from the intent."""
        try:
            ensure(
                isinstance(request, dict) and isinstance(session_id, str) and session_id, "请求或会话无效。"
            )
            validate_payload(request)
            ctx = subset(context, "contract mode catalog as_of")
            timestamp(ctx["as_of"])
            ensure(ctx["contract"] == "sec_tools.v1", "公告工具版本不匹配。")
            key = workspace(user_id, ctx, replay)
            with self.store.edit(key, ctx["as_of"]) as state:
                result = self._process(state, deepcopy(request), ctx, session_id)
                return dict(
                    schema="user_agent.v1",
                    ok=True,
                    as_of=ctx["as_of"],
                    mode=ctx["mode"],
                    **deepcopy(result),
                )
        except RequestError as exc:
            message = str(exc)
        except (ValueError, KeyError, TypeError, AttributeError):
            message = "请核对所选公告、时间范围、材料是否齐全及反馈内容。原有记录未变。"
        except (OSError, RuntimeError):
            message = "服务暂时不可用，请稍后重试。已保存的研究仍可查看。"
        return dict(schema="user_agent.v1", ok=False, screen="notice", message=message)

    def _process(self, state, req, ctx, session):
        action = required(req, "action")
        memory.private_only(state)
        ensure(
            action
            in READ | SUGGEST | EVENT_ACTIONS | {"chat", "confirm", "cancel", "decision", "study", "process", "retry_inquiry"},
            "当前入口不支持这项操作。",
        )
        token = req.get("request_id")
        cache_key = digest([session, token]) if token else None
        if cache_key and cache_key in state["receipts"]:
            receipt = state["receipts"][cache_key]
            ensure(receipt["request"] == digest(req), "请求标识已用于其他操作。")
            return dict(screen="receipt", reused=True, **receipt["result"])
        fingerprint = digest(req)
        approved = False
        if action in {"confirm", "cancel"}:
            proposal = state["proposals"].get(session)
            ensure(proposal and proposal["key"] == required(req, "proposal_id"), "请重新预览待确认的操作。")
            del state["proposals"][session]
            if action == "cancel":
                return dict(screen="cancelled")
            unchanged = ctx["mode"] == "live" or timestamp(proposal["at"]) == timestamp(ctx["as_of"])
            ensure(
                proposal["revision"] == state["revision"] and unchanged,
                "工作区或资料时点已变化，请重新预览。",
            )
            req = proposal["request"]
            action = req["action"]
            approved = True
        if action == "chat":
            selected = selection_for(state, req)
            text = required(req, "text")
            context = (_planning_context(state, selected)
                       if isinstance(self.language.complete, RecordedInteraction) else selected)
            plan = self.language.plan(text, context, ctx["as_of"])
            action = plan.get("action")
            if action not in READ | SUGGEST:
                question = _display_text(plan.get("message")) if action == "clarify" else None
                return dict(screen="clarify", message=question or "请从当前页面选择需要的操作。")
            # Project the intent onto the current operation. Extra echoed context
            # (including the host clock) neither grants authority nor vetoes it.
            fields = {
                "search": "start_date end_date period event_hint terms item_codes forms",
                "tracking": "filter",
                "preference": "scope op",
                "feedback": "kind",
                "track": "from_start",
                "watch_question": "op",
            }
            req = dict(action=action, **subset(plan, fields.get(action, "")))
            if action == "search":
                # Keep a UI selection when the planner omits an unchanged subject.
                # A new company or a market-wide search is a model intent, not a keyword match.
                scope = plan.get("search_scope")
                if scope == "selection" and not (selected.get("company") or selected.get("ciks")):
                    return dict(screen="clarify", message="请先选择公司，或说明要查的公司名称、股票代码。")
                if scope == "company" and not plan.get("company"):
                    return dict(screen="clarify", message="请提供要查询的公司名称或股票代码。")
                if scope != "market":
                    if (
                        scope != "selection"
                        and plan.get("company")
                        and (scope == "company" or plan["company"] != selected.get("company"))
                    ):
                        req.update(subset(plan, "company exchange"))
                    else:
                        req.update(subset(selected, "company exchange ciks"))
            else:
                req.update(subset(selected, "accession event_id report_id"))
                if action in {"research", "filing"}:
                    req.update(subset(selected, "document_ids include_primary auto_documents refresh"))
            if action == "compare":
                req.update(subset(selected, "accessions files auto_documents"))
                if not req.get("accessions") or not req.get("event_id"):
                    return dict(screen="clarify", message="请选中一个已有事件和需要对照的候选公告。")
            if action == "research":
                # The user reviews the question before any materials or model are opened.
                # Older planners only supplied a file-selection focus. Preserve the user's own
                # wording for the team in that case, not an invented answer or planner note.
                brief = _display_text(selected.get("research_question", plan.get("research_question")))
                if not brief and _display_text(plan.get("research_focus")):
                    brief = text
                if brief:
                    req["research_question"] = brief
            if action in {"research", "compare"} and (req.get("auto_documents") or req.get("files")):
                focus = _display_text(selected.get("research_focus", plan.get("research_focus")))
                if focus:
                    req["research_focus"] = focus
            if action in {"research", "filing"} and not req.get("accession"):
                return dict(screen="clarify", message="请先选中要查看或研究的公告。")
            if action in {"feedback", "question", "annotate", "report"} and not req.get("report_id"):
                return dict(screen="clarify", message="请选择具体的研究报告。")
            if (
                action in {"track", "sync", "event", "watch_question", "watch_list"}
                or (action == "preference" and req.get("scope") == "event")
            ) and not req.get("event_id"):
                return dict(screen="clarify", message="请选择要跟踪的研究事件。")
            if action in {"feedback", "preference", "question"}:
                req["text"] = text
            if action == "watch_question":
                if req.get("op", "add") == "remove":
                    if not selected.get("watch_id"):
                        return dict(screen="clarify", message="请选中要停止关注的问题。")
                    req["watch_id"] = selected["watch_id"]
                else:
                    req["text"] = _display_text(plan.get("text")) or text
            if action == "preference":
                req.setdefault("scope", "session")
            if action == "feedback":
                req.setdefault("kind", "other")
            validate_payload(req)
            if action in SUGGEST:
                explanation = _display_text(plan.get("explanation"))
                if action == "watch_question":
                    req = memory.watch_request(state, req)
                return issue_proposal(state, req, session, ctx, explanation)
        if action == "watch_question" and not approved:
            req.update(selection_for(state, req))
            return issue_proposal(state, memory.watch_request(state, req), session, ctx)
        if action in PERSONAL and not approved:
            if action in {"feedback", "preference"}:
                req.update(selection_for(state, req))
            if action == "preference":
                req.setdefault("scope", "session")
                if req.get("op") == "remove":
                    scope = req["scope"]
                    ensure(scope in ("profile", "session", "event"), "请选择偏好范围。")
                    current = memory.view(state, session_id=session, event_id=req.get("event_id"))[scope]
                    item_id = required(req, "item_id")
                    item = next((p for p in current if p["item_id"] == item_id), None)
                    ensure(item and req.get("text", item["text"]) == item["text"],
                           "偏好内容或范围已变化，请刷新后重新选择。")
                    req.update(item_id=item_id, text=item["text"])
            if action == "feedback":
                req.setdefault("kind", "other")
            try:
                memory.apply(
                    {"memory": deepcopy(state.get("memory", {}))},
                    req,
                    session_id=session,
                    as_of=ctx["as_of"],
                )
            except ValueError as exc:
                raise RequestError(str(exc)) from None
            return issue_proposal(state, req, session, ctx)
        try:
            response = self._execute(state, req, ctx, session)
        except FileChoiceNeeded as exc:
            # No research was run. Consume any proposal, without recording a
            # success receipt or letting the model expand the user's scope.
            return dict(screen="choose_files", action=action,
                        **subset(req, "event_id research_question research_focus separate_event"), **exc.choice)
        if action not in READ | {"process", "study", "compare", "annotate", "sync"}:
            state["revision"] += 1
            if cache_key and not response.get("warning") and response.get("screen") != "choose_event":
                receipt = subset(response, "feedback_id item_id changed watch_id")
                if response.get("record"):
                    receipt["report_id"] = response["record"]["report_id"]
                if response.get("event"):
                    receipt["event_id"] = response["event"]["event_id"]
                state["receipts"][cache_key] = dict(request=fingerprint, result=receipt)
        return response

    def _execute(self, state, req, ctx, session):
        op = req["action"]
        flow = Timeline(state, ctx, self.gateway, self.research, self.language)
        event_id, report_id = req.get("event_id"), req.get("report_id")
        if op in PERSONAL:
            if op == "feedback":
                req.update(selection_for(state, req))
            if op == "preference" and req.get("scope") == "event":
                event_for(state, event_id)
            try:
                receipt = memory.apply(state, req, session_id=session, as_of=ctx["as_of"])
            except ValueError as exc:
                raise RequestError(str(exc)) from None
            return dict(screen="saved", **receipt)
        if op == "search":
            return search(self.gateway, req, ctx)
        if op == "filing":
            result = self.gateway.call("get_filing", subset(req, "accession document_ids"), context=ctx)
            return dict(screen="filing", result=result)
        if op == "research":
            return flow.research_one(req)
        if op in {"watch_list", "watch_question"}:
            event = event_for(state, event_id)
            if op == "watch_list":
                return dict(screen="watch_list", event_id=event_id, items=memory.watches(event))
            return memory.change_watch(event, req, ctx["as_of"])
        if op == "retry_inquiry":
            return flow.retry_inquiry(report_id, required(req, "inquiry_id"))
        if op == "event":
            return event_view(state, event_id)
        if op == "report":
            return report_view(state, report_id)
        if op == "question":
            return flow.question(report_id, required(req, "text"))
        if op == "records":
            rows = reversed(list(state["records"].values()))
            return dict(
                screen="records",
                items=[record_card(r) for r in rows if not event_id or r["event_id"] == event_id],
            )
        if op == "tracking":
            view = req.get("filter", "all")
            filters = dict(
                all=lambda e: True,
                new=lambda e: bool(event_card(e)["unread"]),
                pending=lambda e: bool(e["candidates"] or event_card(e)["source_notices"]),
                active=lambda e: not e["ended"],
                ended=lambda e: e["ended"],
            )
            ensure(view in filters, "请选择全部、有新进展、待核对、进行中或已结束。")
            items = [
                event_card(e)
                for e in reversed(list(state["events"].values()))
                if e["tracking"] and filters[view](e)
            ]
            return dict(screen="tracking", items=items)
        if op in EVENT_ACTIONS:
            e = event_for(state, event_id)
            if op == "track":
                return flow.track(e, req)
            if op in {"history", "sync"}:
                return flow.scan(e, req, history=op == "history")
            if op == "compare":
                return flow.compare(e, accessions(req), req)
            if op == "attach":
                return flow.attach(e, accessions(req), req)
            if op == "resume":
                return flow.resume(e)
            if op == "cancel_batch":
                return flow.cancel_batch(e)
            if op == "dismiss":
                queued = {d["id"] for d in e.get("pending", {}).get("docs", [])}
                ensure(
                    not queued.intersection(accessions(req)),
                    "候选正在分期研究。请先取消未完成的批次，再排除此公告。",
                )
                for acc in accessions(req):
                    if e["candidates"].pop(acc, None):
                        e["dismissed"].append(acc)
                        if acc in e["unread"]:
                            e["unread"].remove(acc)
            if op == "read_updates":
                e["unread"] = []
                for notice in e.get("source_notices", {}).values():
                    notice["read"] = True
            if op == "set_ended":
                ensure(type(req.get("ended")) is bool, "请确认事件是否已结束。")
                e["ended"] = req["ended"]
            return event_view(state, event_id)
        if op == "decision":
            row = record_for(state, report_id)
            e = event_for(state, row["event_id"])
            if "conclusion" in req:
                ensure(isinstance(req["conclusion"], str), "个人结论可填写文字或留空。")
                # Compare only this note, inside the store's locked edit. Existing
                # records predate the counter. A legacy first write can fill a
                # pristine blank but can never replace or re-fill an edited note.
                revision = row.get("conclusion_revision", 0)
                pristine = "conclusion_revision" not in row and not row.get("conclusion")
                expected = req.get("expected_conclusion_revision", 0 if pristine else None)
                ensure(type(expected) is int and expected == revision,
                       "个人结论版本已变化或缺失，本次未保存。请复制草稿，刷新页面后对照最新结论再修改。")
                row["conclusion"] = req["conclusion"]
                row["conclusion_revision"] = revision + 1
            if "decision" in req:
                decision = req["decision"]
                ensure(decision in ("continue", "stop"), "请选择继续关注或不再关注。")
                ensure(decision == "stop" or e.get("started"), "请先选择加入跟踪。")
                row["decision"] = e["decision"] = decision
                e["tracking"] = decision == "continue"
            return dict(screen="decision", record=record_card(row), event=event_card(e))
        if op == "profile":
            return dict(screen="profile", **memory.view(state, session_id=session, event_id=event_id))
        if op == "annotate":
            r = record_for(state, report_id)
            personal = memory.view(state, session_id=session, event_id=r["event_id"])
            prefs = {k: [x["text"] for x in personal[k]] for k in ("profile", "session", "event")}
            if not any(prefs.values()):
                return dict(screen="annotation", text="", report_id=report_id)
            personal = for_investor(r["frame"], agent=self, profile=prefs)["personal"]
            return dict(
                screen="annotation",
                text=(personal or {}).get("text", ""),
                report_id=report_id,
            )
        if op == "process":
            return presentation(state, report_id)
        if op == "study":
            source = self.study or dict(status="not_run", selected=None, improvement_rounds=[])
            return dict(
                screen="study",
                study=subset(
                    source,
                    "schema status change comparison improvement_rounds policy_trials selected reason release_hash",
                ),
            )
        raise RequestError("当前入口不支持这项操作。")


# Compatibility with the existing 工作台 adapter imports.
UserAgent = UserInteractionAgent
