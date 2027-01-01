"""Translate cited data into report.v1. No editorial decisions or text matching."""

from datetime import date
from decimal import Decimal, InvalidOperation, getcontext

from ..evidence import BLANK
from .records import flag, index, items, strings, text, token

STATES = {
    "phase": ("signed", "completed", "terminated"),
    "regulator": ("extended", "cleared"),
    "vote": ("approved", "rejected"),
}


class Archive:
    def __init__(self, req):
        self.docs = {d["id"]: d for d in req["visible"]}
        self.current = req["trigger_id"]
        self.doc = self.docs[self.current]
        self.opened = {}
        self.problems = []

    def locate(self, values, current_only=False):
        """Never promote a supplied quote to evidence. Only material IDs in the prefix exist."""
        result = []
        for value in items(values):
            ref = value if isinstance(value, dict) else {"index": value}
            key = text(ref.get("id", self.current))
            doc = self.docs.get(key)
            raw_index = ref.get("index")
            i = index(raw_index)
            if doc and (not current_only or key == self.current):
                if doc["kind"] == "quote" and raw_index is None:
                    located = dict(
                        id=key, index=None, as_of=doc["available_at"], price=doc["price"]
                    )
                elif (
                    doc["kind"] == "filing"
                    and type(i) is int
                    and 0 <= i < len(doc["passages"])
                    and (key != self.current or i in self.opened)
                ):
                    located = dict(id=key, index=i, as_of=doc["available_at"])
                else:
                    located = None
                if located:
                    if located not in result:
                        result.append(located)
                    continue
            problem = dict(unlocated=value)
            if problem not in self.problems:
                self.problems.append(problem)
        return result

    def evidence(self, field, refs):
        for ref in refs:
            key, i = ref["id"], ref["index"]
            doc = self.docs[key]
            quote = doc["price"] if i is None else doc["passages"][i]
            yield dict(field=field, id=key, index=i, quote=quote)


def public_value(key, value):
    if key in STATES and token(value) in STATES[key]:
        return token(value)
    if key in ("latest_date", "closed_at"):
        return date.fromisoformat(text(value)).isoformat()
    if key == "offer_usd":
        amount = Decimal(str(value).strip().removeprefix("$"))
        if amount.is_finite() and amount > 0 and amount.adjusted() < getcontext().Emax:
            return str(amount)
    raise ValueError("No public representation")


def project(old, reading, archive):
    """Represent explicit changes. Keep unsupported claims and last known values distinct."""
    before = old.get("terms", BLANK)
    terms = dict(before)
    evidence = [e for e in old.get("evidence", []) if e["field"] in terms]
    pending = dict(old.get("field_holds", {}))
    updates = reading.get("updates", {})
    uncertain = {token(k) for k in strings(reading.get("uncertain_fields"))}
    if not reading:
        uncertain.add("updates")
    elif (
        "updates" in pending
        and text(reading.get("reconciles")) == pending["updates"]["document"]
        and archive.locate(reading.get("sources"), current_only=True)
    ):
        pending.pop("updates")
    if not isinstance(updates, dict):
        archive.problems.append(dict(field="updates", reason="invalid_container"))
        updates = {}
        uncertain.add("updates")

    def hold(key, reason):
        prior = pending.get(key, {})
        pending[key] = dict(
            document=archive.current,
            reason=reason,
            last_known=prior.get("last_known", before.get(key)),
        )
        supplied = updates.get(key)
        if supplied is not None and not isinstance(supplied, dict):
            supplied = dict(value=supplied)
        if isinstance(supplied, dict) and reason != "future_date" and key in terms:
            raw = supplied.get("value")
            if type(raw) in (str, int, float) and not (
                key == "closed_at" and text(raw) > archive.doc["available_at"][:10]
            ):
                pending[key]["proposed"] = raw
            pending[key]["sources"] = archive.locate(supplied.get("sources"), True)
        if key in terms and key != "price_usd":
            terms[key] = BLANK[key]
        problem = dict(field=key, reason=reason)
        if problem not in archive.problems:
            archive.problems.append(problem)

    for key in sorted(uncertain & ((terms.keys() | {"updates"}) - {"price_usd"})):
        hold(key, "uncertain")
    for key, raw in updates.items():
        if key in uncertain:
            continue
        if key not in terms or key == "price_usd":
            archive.problems.append(dict(field=key, reason="not_a_filing_term"))
            hold("updates", "unmapped_fields")
            continue
        item = raw if isinstance(raw, dict) else dict(value=raw)
        refs = archive.locate(item.get("sources"), current_only=True)
        if not refs:
            hold(key, "missing_source")
            continue
        withdraw = flag(item.get("withdraw", False))
        if withdraw is None or (withdraw and item.get("value") is not None):
            hold(key, "ambiguous_change")
            continue
        try:
            value = BLANK[key] if withdraw else public_value(key, item.get("value"))
        except (ValueError, InvalidOperation):
            hold(key, "outside_public_format")
            continue
        if key == "closed_at" and value and value > archive.doc["available_at"][:10]:
            hold(key, "future_date")
            continue
        if key == "offer_usd" and value and before[key] and Decimal(value) == Decimal(before[key]):
            value = before[key]
        terms[key] = value
        pending.pop(key, None)
        evidence = [e for e in evidence if e["field"] != key] + list(archive.evidence(key, refs))
    # The public schema has no representation for two incompatible values.
    # Never choose a winner, infer a phase from a date or calculate on mixed versions.
    if (
        pending.get("closed_at", {}).get("reason") == "future_date"
        and terms["phase"] == "completed"
    ):
        hold("phase", "inconsistent_dates")
    if terms["closed_at"] and terms["phase"] != "completed":
        if "phase" not in pending:
            hold("phase", "inconsistent_terms")
        hold("closed_at", "inconsistent_terms")
    evidence = [e for e in evidence if e["field"] not in pending]
    evidence.extend(archive.evidence("event", archive.locate(reading.get("sources"), True)))
    changes = [dict(key=k, before=before[k], after=v) for k, v in terms.items() if before[k] != v]
    return dict(
        terms=terms,
        evidence=evidence,
        changes=changes,
        held_fields=sorted(pending),
        field_holds=pending,
    )


def can_calculate(projection):
    return (
        projection["terms"]["phase"] == "signed"
        and not projection["terms"]["closed_at"]
        and not {"phase", "closed_at", "offer_usd", "updates"} & projection["field_holds"].keys()
    )


def category(draft, facts):
    if not draft:
        return "pending"
    if facts["terms"]["phase"] in ("completed", "terminated"):
        return "closed"
    selected = token(draft.get("category"))
    return selected if selected in ("candidate", "exclude", "closed") else "pending"
