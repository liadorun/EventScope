"""Delivered, time-stamped research. Source paragraphs stay in the disclosure archive."""
from copy import deepcopy

from common.bridge import digest
from ..model import compact


def factual_context(old):
    if not old:
        return None
    return dict(terms=old["terms"], origins=old["memory"]["origins"])


def approved_entry(doc, report, review, recap):
    """Keep the original contributions separate. Never parse a conclusion from the text."""
    return deepcopy(dict(
        document=doc["id"], as_of=doc["available_at"], event=report["event_description"],
        terms=report["terms"], changes=report["changes"], category=report["category"],
        view=report["summary"], risks=report["risks"][:-1] if review.get("caveat") else report["risks"],
        next_checks=report["next_checks"],
        missing=report["missing"], review={k:review[k] for k in ("reason","caveat","sources") if k in review},
        recap=recap, refs=list(dict.fromkeys(e["index"] for e in report["evidence"] if e["id"]==doc["id"]))))


def display_summary(report, recap):
    body = report["summary"]
    if recap:
        body += "\n\n独立复盘\n" + recap["summary"]
    if report["category"]=="closed" and report["next_checks"]:
        body += "\n\n结案后可选研究\n" + "\n".join(report["next_checks"])
    return body


def commit(req, report, review, recap):
    """Append research notes. The watch list is a current display, never a truth label."""
    doc = req["visible"][-1]
    prior = (req["previous"] or {}).get("memory", {})
    sequence = prior.get("sequence",0) + 1
    state = deepcopy(prior) if prior else dict(
        schema="research_memory.v1", history=[], origins={}, queue=[], last_view=None,
        # Empty compatibility fields for readers of research.v1. V3 never grades a hypothesis.
        active=[], totals=dict(proposed=0,confirmed=0,refuted=0,unresolved=0,superseded=0))
    event = dict(document=doc["id"],as_of=req["as_of"],kind=doc["kind"],sequence=sequence,
                 parent=state.pop("head",None),changes=deepcopy(report["changes"]),
                 judgment=None,opened=[],updates=[],questions=[])
    state["sequence"] = sequence
    for change in report["changes"]:
        state["origins"][change["key"]] = dict(document=doc["id"],as_of=req["as_of"])
    quote = doc["kind"]=="quote"
    ending = report["category"] in ("closed","exclude")
    if not quote:
        details = report.get("delivery")
        note = {k:v for k,v in (review or {}).items() if k!="caveat"} if details else review
        state["history"].append(approved_entry(doc,report,note,recap))
        if details:
            state["history"][-1]["delivery"] = deepcopy(details)
        if report.get("case_memory"):
            state["history"][-1]["case_memory"] = deepcopy(report["case_memory"])
        checks = report["next_checks"]
        judgment = dict(view=report["summary"],priority=report["category"],as_of=req["as_of"],
                        next="" if ending else " ".join(checks),recap=deepcopy(recap))
        report["summary"] = display_summary(report,recap)
        if details:
            from .disclosure import public_summary
            judgment["delivery"] = deepcopy(details)
            report["summary"] = public_summary(report["summary"],details)
        if report["category"]=="closed" and checks:
            judgment["leads"] = dict(questions=checks)
        event["judgment"] = judgment
        state["last_view"] = dict(document=doc["id"],**deepcopy(judgment))
        state.setdefault("first_view",deepcopy(state["last_view"]))
        # Keep the author's order, even if the same wording occurs in two different lists.
        old = {(q["kind"],q["text"]):q for q in state["queue"]}
        current = {}
        if not ending:
            for kind,texts in (("check",checks),("gap",report["missing"])):
                for text in texts:
                    key = (kind,text)
                    if key in current or (kind=="gap" and text=="同股报价" and report["category"]=="candidate"):
                        continue
                    row = old.get(key)
                    if row is None:
                        row = dict(id=f"{sequence}.{len(current)+1}",origin=doc["id"],kind=kind,
                                   text=text,created_at=req["as_of"])
                        event["questions"].append(dict(row,status="opened"))
                    current[key] = row
        event["questions"].extend(dict(q,status="retired") for k,q in old.items() if k not in current)
        state["queue"] = list(current.values())
    report["next_checks"] = [q["text"] for q in state["queue"] if q["kind"]=="check"]
    if not ending:
        report["missing"] = [q["text"] for q in state["queue"] if q["kind"]=="gap"]
        if report["category"]=="candidate" and report["terms"]["price_usd"] is None:
            report["missing"].append("同股报价")
    report["tracking"].update(pending=list(report["next_checks"]),resolved=[],
        retired=[q["text"] for q in event["questions"] if q["status"]=="retired"])
    state["head"] = digest(dict(event=event,snapshot=state))
    report.update(memory=state,research=dict(schema="research.v1",event=event,
                  origin="quote_only" if quote else report["mode"]))
    return state


def materialize(entry, documents):
    """Resolve an approved entry against its own original document at the given cutoff."""
    doc = documents[entry["document"]]
    return dict(deepcopy(entry), evidence={i:doc["passages"][i] for i in entry["refs"]})


def wire_size(value):
    # Packet JSON is escaped once more inside the chat request.
    return len(compact(compact(value)).encode("utf-8"))


def recall(entries, documents, budget):
    """Prioritize complete research notes over optional verbatim excerpts. Never clip a sentence."""
    result = dict(history=[], omitted=[], evidence_omitted=[])
    if not entries:
        return result
    # Keep the first thesis and latest update, then work backwards. Deliver in time order.
    order = list(dict.fromkeys([len(entries)-1, 0, *reversed(range(len(entries)))]))
    kept = {}
    for i in order:
        entry = entries[i]
        cost = wire_size(entry) + 1
        if cost <= budget:
            kept[i] = entry
            budget -= cost
    for i in sorted(set(range(len(entries))) - kept.keys()):
        result["omitted"].append(entries[i]["document"])
    for i, entry in kept.items():
        if not entry["refs"]:
            continue
        full = materialize(entry, documents)
        cost = wire_size(full) - wire_size(entry)
        if cost <= budget:
            kept[i] = full
            budget -= cost
        else:
            result["evidence_omitted"].append(entry["document"])
    result["history"] = [kept[i] for i in sorted(kept)]
    return result


def research_record(entry):
    """Retrieve the author's original position without a later verdict or book analogy."""
    return {k:v for k,v in entry.items() if k not in ("review","case_memory")}


def role_history(role, entries, documents, budget):
    """Attach first-hand evidence to each role's view of the same immutable timeline."""
    fields = ("document","as_of","refs")
    if role!="review":
        fields += ("delivery",)
    if role == "research":
        fields += ("next_checks","missing")
    notes = [research_record(e) if role in ("master","tracking") else
             {k:e[k] for k in fields if k in e} for e in entries]
    # Keep all feasible historical positions and cited paragraphs ahead of optional context.
    result = recall(notes, documents, budget)
    history = result["history"]
    coverage = result["coverage"] = {
        e["document"]: "cited" if e.get("evidence") else "none" for e in history}
    room = budget - wire_size(result)
    for e in reversed(history):
        key = e["document"]
        passages = documents[key]["passages"]
        if not passages or room < 0:
            continue
        expanded = dict(e, evidence=dict(enumerate(passages)))
        cost = wire_size(expanded) - wire_size(e)
        if cost <= room:
            e["evidence"] = expanded["evidence"]
            coverage[key] = "full"
            room -= cost
    return result
