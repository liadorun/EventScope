"""Map the reader's findings to report.v1. No matching of financial prose."""
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation

from common.bridge import require
from ..evidence import BLANK


CATEGORIES = ("candidate", "pending", "closed", "exclude")
STATES = {"phase": {"signed", "completed", "terminated"},
          "vote": {"approved", "rejected"}, "regulator": {"extended", "cleared"}}


def strings(items):
    if isinstance(items, str):
        items = [items]
    return [v.strip() for v in items if isinstance(v, str) and v.strip()] if isinstance(items, list) else []


def indices(values, passages, document):
    """Resolve local indexes and document-qualified references against the text actually shown."""
    if not isinstance(values, list):
        values = [values]
    out = []
    for i in values:
        if isinstance(i, dict):
            # This is also the reference shape the team sends to the model.
            if i.get("id") != document:
                continue
            i = i.get("index")
        if isinstance(i, str):
            i = i.strip()
            # Strip only the exact current ID. Never guess from trailing digits.
            if i.startswith((document + "-", document + ":")):
                i = i[len(document)+1:].strip()
            if not i.isdecimal():
                continue
            try:
                i = int(i)
            except ValueError:
                continue
        if type(i) is int and i in passages and i not in out:
            out.append(i)
    return out


def value_for(field, value):
    if field in STATES and isinstance(value, str) and value in STATES[field]:
        return value
    if field in ("latest_date", "closed_at") and isinstance(value, str):
        return date.fromisoformat(value).isoformat()
    if field == "offer_usd":
        amount = Decimal(str(value).strip().removeprefix("$"))
        if amount.is_finite() and amount > 0:
            return str(amount)
    raise ValueError("不能作为本期条款")


def facts(req, reading, passages):
    """Apply an evidence-backed delta. Surface field problems to the supervisor."""
    old = req["previous"] or {}
    before = old.get("terms", BLANK)
    terms = dict(before)
    category = reading.get("category")
    if isinstance(category,str):
        category = category.strip().lower()
    require(category in CATEGORIES, "公告解读缺少事件分类")
    event = reading.get("event")
    require(isinstance(event, str) and event.strip(), "公告解读缺少事件说明")
    updates = reading.get("updates") or {}
    require(isinstance(updates, dict), "条款更新需要字段和值")
    evidence = [deepcopy(e) for e in old.get("evidence", []) if e["field"] in terms]
    issues = []
    trigger = req["trigger_id"]

    def cite(field, refs):
        evidence.extend(dict(field=field, id=trigger, index=i, quote=passages[i]) for i in refs)

    for key, item in updates.items():
        if key not in terms or key == "price_usd" or item is None:
            continue
        item = item if isinstance(item, dict) else {"value":item}
        if item.get("value") in (None, "", "unknown"):
            continue
        refs = indices(item.get("sources"), passages, trigger)
        try:
            value = value_for(key, item["value"])
        except (ValueError, InvalidOperation):
            issues.append(key + " 的值无法写入共享条款，保留前值。")
            continue
        if not refs:
            issues.append(key + " 没有可定位的本期依据，保留前值。")
            continue
        if key == "offer_usd" and before[key] and Decimal(before[key]) == Decimal(value):
            value = before[key]
        terms[key] = value
        evidence = [e for e in evidence if e["field"] != key]
        cite(key, refs)
    cite("event", indices(reading.get("sources"), passages, trigger))
    cited = any(e["id"] == trigger for e in evidence)
    signed_offer = terms["phase"] == "signed" and bool(terms["offer_usd"])
    if not cited:
        issues.append("本期事件没有可定位的原段。")
        category = "pending"
    if terms["phase"] in ("terminated","completed"):
        if category != "closed":
            issues.append("初判分类与披露的完成或终止状态有出入，请核对。")
        category = "closed"
    elif category == "closed":
        issues.append("结案尚无已完成或终止的条款依据。")
        category = "pending"
    if category == "candidate" and not signed_offer:
        issues.append("固定现金收购的签约或每股对价仍需核实。")
        category = "pending"
    # Reuse the existing factual prerequisites. The analyst chooses the research category.
    options = (["candidate","pending"] if category in ("candidate","pending") and cited and signed_offer
               else [category])
    changes = [dict(key=k,before=before[k],after=v) for k,v in terms.items() if before[k]!=v]
    return dict(event=event, focus=reading.get("focus"), request_recap=reading.get("request_recap") is True,
                submitted_category=reading.get("category"),
                category=category, category_options=options, terms=terms,
                changes=changes, evidence=evidence, unresolved=issues)


def draft_report(req, facts, draft, passages):
    summary = draft.get("summary")
    require(isinstance(summary, str) and summary.strip(), "研究报告缺少正文")
    evidence = list(facts["evidence"])
    for i in indices(draft.get("sources"), passages, req["trigger_id"]):
        if not any(e["id"] == req["trigger_id"] and e["index"] == i for e in evidence):
            evidence.append(dict(id=req["trigger_id"],field="research",index=i,quote=passages[i]))
    choice = draft.get("category")
    if isinstance(choice,str):
        choice = choice.strip().lower()
    category = choice if choice in facts["category_options"] else facts["category"]
    queue = (req["previous"] or {}).get("memory",{}).get("queue",[])
    def current(key, kind):
        if key in draft:
            return strings(draft[key])
        if category in ("closed","exclude"):
            return []
        return [q["text"] for q in queue if q["kind"]==kind]
    return dict(category=category, terms=facts["terms"], changes=facts["changes"],
                summary=summary, risks=strings(draft.get("risks")), next_checks=current("next_checks","check"),
                missing=current("missing","gap") + facts["unresolved"], evidence=evidence,
                method_checks=[], event_description=facts["event"])
