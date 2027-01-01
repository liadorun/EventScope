"""Archived structured follow-ups for legacy fixtures. V3 uses history.commit."""
from .filing import indices
from .memory import advance
from .history import approved_entry


# Only grammatical variants of the action field. Never infer a decision from prose.
ACTION_FORMS = {"strengthened":"strengthen", "weakened":"weaken", "challenged":"challenge",
                "partially_answered":"partial", "unanswered":"open"}


def legacy_notes(state):
    """Compatibility only for callers that explicitly supplied structured study notes."""
    if not state.get("active") and not state.get("assessments"):
        return {}
    hypotheses = [dict(h,status="unverified",
                       refs=[dict(id=r["id"],index=r["index"]) for r in h["refs"]])
                  for h in state["active"]]
    return dict(hypotheses=hypotheses, assessments=state.get("assessments",[]), questions=state["queue"])


def rows(obj):
    if isinstance(obj,dict):
        obj=[obj]
    return [v for v in obj if isinstance(v,dict)] if isinstance(obj,list) else []


def words(value):
    return value.strip() if isinstance(value,str) else ""


def prepare_follow_up(req, draft, passages, report):
    """Keep grounded observations even when the author gives no state transition."""
    state = (req["previous"] or {}).get("memory",{})
    document = req["trigger_id"]
    known = {item["id"] for item in state.get("queue",[])}
    claims = {item["id"] for item in state.get("active",[])}
    changes, proposed, notes = [], [], []
    for item in rows(draft.get("follow_up")):
        key = words(item.get("id"))
        reason = words(item.get("reason"))
        refs = indices(item.get("sources"),passages,document)
        action = words(item.get("result")).lower()
        outcome = ACTION_FORMS.get(action,action)
        if key not in known and key not in claims:
            notes.append(dict(id=key, submitted=item, reason="找不到对应的待查问题或假设。"))
            continue
        if not refs or not reason:
            # Explicitly carrying an item over requires no new citation.
            if outcome not in ("open","hold") or item.get("sources"):
                notes.append(dict(id=key, submitted=item, reason="缺少说明或未定位到本期原段，保留原状态。"))
            continue
        # Only explicit decisions change status. A neutral observation needs no action word.
        actions = ("answered","partial") if key in known else ("confirmed","refuted","strengthen","weaken","challenge")
        if outcome not in actions:
            if outcome not in ("open","hold","partial",""):
                notes.append(dict(id=key, submitted=item, reason="未识别状态变化，仅保留观察和依据。"))
            outcome = "open" if key in known else "hold"
        change = dict(id=key, result=outcome, reason=reason, sources=refs)
        if action and outcome != action:
            change["submitted_result"] = action
        changes.append(change)
    if report["category"] != "exclude":
        for item in rows(draft.get("hypotheses")):
            claim = words(item.get("claim"))
            refs = indices(item.get("sources"),passages,document)
            if claim and not refs:
                notes.append(dict(claim=claim,submitted=item,reason="没有定位到本期依据，仅供审稿核查，未登记。"))
            elif claim and not any(h["claim"]==claim for h in state.get("active",[])+proposed):
                proposed.append(dict(claim=claim, basis=words(item.get("basis")),
                                     test=words(item.get("test")), sources=refs))
    return dict(reflection=words(draft.get("reflection")), follow_up=changes,
                hypotheses=proposed, unresolved=notes)


def add_evidence(report, trigger, items, passages, field="research"):
    for item in items:
        for i in item["sources"]:
            if not any(e["id"]==trigger and e["index"]==i for e in report["evidence"]):
                report["evidence"].append(dict(field=field,id=trigger,index=i,quote=passages[i]))


def legacy_proposal(old, doc, report, assessment):
    state = old.get("memory",{})
    pending = {q["id"]:q for q in state.get("queue",[])}
    reviews = {h["id"]:dict(effect="hold",reason="本期没有可用于检验的新依据。",refs=[])
               for h in state.get("active",[])}
    def references(item):
        return [dict(id=doc["id"],index=i,quote=doc["passages"][i]) for i in item["sources"]]

    answers, partial, observations = {}, {}, {}
    for change in assessment["follow_up"]:
        key = change["id"]
        if change["result"] in ("partial","open","hold"):
            target = partial if change["result"]=="partial" else observations
            target[key] = dict(document=doc["id"],reason=change["reason"],sources=change["sources"])
        elif key in pending:
            answers[key] = dict(question=pending[key]["text"], answer=change["reason"],
                                refs=references(change))
        else:
            reviews[key] = dict(effect=change["result"], reason=change["reason"],
                                refs=references(change))
    # A separate observation must not overwrite a decision about the same hypothesis.
    for key in reviews.keys() & observations.keys():
        note = observations[key]
        if reviews[key]["effect"]=="hold":
            reviews[key].update(reason=note["reason"],refs=references(note))
    proposed = []
    kinds = {}
    ending = report["category"] in ("closed","exclude")
    if not ending:
        proposed = [dict(claim=h["claim"],basis=h["basis"],test=h["test"],refs=references(h),replaces=None)
                    for h in assessment["hypotheses"]]
        kinds.update({text:"check" for text in report["next_checks"]})
        kinds.update({text:"gap" for text in report["missing"]
                      if report["category"]!="candidate" or text!="同股报价"})
    watch = [q["text"] for key,q in pending.items() if key not in answers and q["kind"]=="check"]
    watch.extend(text for text,kind in kinds.items() if kind=="check")
    judgment = dict(view=report["summary"],priority=report["category"],
                    next="" if ending else " ".join(dict.fromkeys(watch)),
                    reflection=assessment["reflection"],as_of=doc["available_at"])
    if report["category"]=="closed" and (assessment["hypotheses"] or report["next_checks"]):
        # Preserve the reviewed ideas in the closing judgment, outside H/Q tracking and scoring.
        judgment["leads"] = dict(hypotheses=assessment["hypotheses"],questions=report["next_checks"])
    return dict(judgment=judgment, hypotheses=proposed, reviews=reviews, answers=answers, partial=partial,
                observations=observations,
                questions=list(kinds), kinds=kinds, reviewed_sources=True)


def display_leads(leads):
    lines = ["结案后可选研究（尚未验证，未开启跟踪）"]
    for item in leads["hypotheses"]:
        sources = "、".join(str(i) for i in item["sources"])
        lines.append("假设　" + item["claim"] + "（本期原段 " + sources + "）")
        if item["basis"]:
            lines.append("依据与前提　" + item["basis"])
        if item["test"]:
            lines.append("可核查　" + item["test"])
    lines.extend("待查　" + q for q in leads["questions"])
    return "\n".join(lines)


def commit_research(req,report,assessment,review=None,recap=None):
    """Called only after audit acceptance or a local quote update."""
    doc = req["visible"][-1]
    old = req["previous"] or {}
    quote = doc["kind"]=="quote"
    proposal = None
    if not quote:
        proposal = legacy_proposal(old,doc,report,assessment)
        proposal["entry"] = approved_entry(doc,report,review,recap)
        if recap:
            proposal["judgment"]["recap"] = recap
            report["summary"] += "\n\n独立复盘\n" + recap["summary"]
    memory,event = advance(old.get("memory"),doc["id"],req["as_of"],doc["kind"],
                           report["category"],proposal,{},report["changes"])
    queue = memory["queue"]
    checks = [q["text"] for q in queue if q["kind"]=="check"]
    gaps = [q["text"] for q in queue if q["kind"]=="gap"]
    # Price availability is derived from the typed terms, never from model wording.
    if report["category"]=="candidate" and report["terms"]["price_usd"] is None and "同股报价" not in gaps:
        gaps.append("同股报价")
    if report["category"] in ("exclude","closed") and not quote:
        gaps=list(report["missing"])
        leads = event["judgment"].get("leads")
        if leads:
            report["summary"] += "\n\n" + display_leads(leads)
    report["next_checks"],report["missing"] = checks,gaps
    report["tracking"].update(pending=list(checks),
        resolved=[q["text"] for q in event["questions"] if q["status"]=="answered"],
        retired=[q["text"] for q in event["questions"] if q["status"]=="retired"])
    report.update(memory=memory,research=dict(schema="research.v1",event=event,
                  origin="quote_only" if quote else report["mode"]))
    return memory
