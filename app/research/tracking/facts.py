"""Bounded filing tools. Require affirmative language for each state transition."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import re
from common.bridge import require
from ..evidence import BLANK
from ..offline import SIGN, OFFER
from ..votes import vote_results

DATE = r"(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, 20\d\d"
RULES = {
    "agreement": ["entered into an agreement", "signed a definitive", "merger agreement was signed"],
    "cash": ["in cash per share", "in cash, without interest", "per share in cash", "in cash."],
    "conditions": ["waiting period under", "applicable waiting period", "subject to customary conditions"],
    "vote": ["approved the adoption", "shareholders approved", "stockholders approved", "shareholders adopted",
             "stockholders adopted", "voted against", "failed to approve"],
    "item": ["proposal to approve the merger agreement", "proposal to adopt the merger agreement"],
    "outcome": ["proposals were approved", "proposal was approved"],
    "end": ["completed the acquisition of", "merged with and into", "merger was consummated",
            "merger had been consummated", "merger was completed", "merger has closed"],
    "withdrawal": ["announced the termination of", "merger agreement was terminated",
                   "merger agreement has been terminated", "terminated the merger agreement"],
    "antitrust": ["second request extends", "all required regulatory approvals", "had not received regulatory approval"],
    "calendar": ["merger is expected to close", "merger is expected to be completed", "merger agreement may be terminated"],
}
MONEY = r"price of \$([\d,]+(?:\.\d+)?) per share of (?:the )?[^.;]{0,50}(?:capital|common) stock(?:, par value \$[\d.]+)?[^;]{0,60}?, in cash\b"
TERMINATED = (r"announced the termination of (?:its |the )?(?:definitive )?merger agreement\b|"
              r"\bmerger agreement (?:was|has been) terminated\b|\bterminated the merger agreement\b")
DONE = (r"completed the acquisition of|(?:the )?merger (?:was |has been |had been )(?:consummated|completed)|"
        r"merger (?:has )?closed\b|merger sub merged with and into")
UNCERTAIN = r"\b(?:if|unless|whether|assuming|might|could|has not|had not|not yet|may be|may have|would be|expected to|plans? to|intends? to|non.binding|did not)\b"


def iso(m):
    return datetime.strptime(m, "%B %d, %Y").date().isoformat()


def find_sections(doc, tools):
    from ..model import search
    groups = {}
    for k, words in RULES.items():
        hits = search(tools, doc["id"], words)
        tools.trace[-1].update(method="mandatory", topic=k)
        groups[k] = [x["index"] for x in hits["hits"][:3]]
    return groups


def inspect(req, opened):
    old = req["previous"]
    before = deepcopy(old["terms"] if old else BLANK)
    doc = req["visible"][-1]
    updates, refs, notes = {}, {}, {}
    def mark(field, value, *indices):
        if field in updates and field == "offer_usd":
            require(Decimal(updates[field]) == Decimal(value), "存在冲突的每股金额")
        else:
            require(field not in updates or updates[field] == value, "公告出现互相冲突的状态")
        updates[field] = value
        refs[field] = list(indices)
    signed = None
    motions, decisions = [], []
    for i, p in opened.items():
        def has(pattern):
            return re.search(pattern, p, re.I)
        if has(SIGN) and not has(r"non.binding|(?:if|not|never|may have|would have)\b.{0,80}(?:entered into|signed|executed)"):
            signed = i
        m = has(OFFER) or has(MONEY)
        if (m and has(r"\bshares?\b") and has(r"common stock|capital stock|merger consideration")
                and not has(r"termination fee|exercise price|in cash (?:and|or|plus)\b|at (?:the )?holder.s election|"
                            r"not (?:be )?(?:converted|entitled)|non.binding|stock option|in lieu of fractional")):
            amount = Decimal(m[1].replace(",", ""))
            if amount > 0:
                mark("offer_usd", str(amount), i)
        for outcome, _ in vote_results(p):
            mark("vote", outcome, i)
        if has(r"^\s*\(1\)\s*the proposal to (?:approve|adopt) the merger agreement[.;]?\s*$"):
            motions.append(i)
        if has(r"^the first(?: and (?:third|second|fourth))? proposals? (?:was|were) approved by the requisite vote of the company.s (?:shareholders|stockholders)\b"):
            decisions.append(i)
        if has(r"subject to customary (?:closing )?conditions|applicable waiting period"):
            notes["conditions"] = i
        if has(r"merger agreement may be terminated"):
            notes["termination_right"] = i
        if has(r"had not received regulatory approval"):
            notes["outstanding"] = i
        if has(r"second request extends the waiting period") and not has(UNCERTAIN):
            mark("regulator", "extended", i)
        if has(r"all (?:required|necessary) regulatory approvals (?:have been|were) (?:received|obtained)") and not has(UNCERTAIN):
            mark("regulator", "cleared", i)
        estimate = has(r"merger is expected to (?:close|be completed) (?:on|by) ("+DATE+r")")
        if estimate and not has(r"\b(?:if|unless|termination)\b"):
            mark("latest_date", iso(estimate[1]), i)
        for sentence in re.split(r"(?<=[.?!])\s+(?=[A-Z])", p):
            if re.search(UNCERTAIN, sentence, re.I):
                continue
            if re.search(TERMINATED, sentence, re.I) and not re.search(r"\b(?:never|not|denied|may|rumor)\b", sentence, re.I):
                mark("phase", "terminated", i)
            if re.search(DONE, sentence, re.I) and not re.search(r"\b(?:never|not|denied|may|rumor)\b", sentence, re.I):
                mark("phase", "completed", i)
                match = re.search(r"^On ("+DATE+r")(?=,| \((?:the )?[“\"]?Closing Date)", sentence, re.I)
                if not match:
                    match = re.search(r"(?:closed|completed|consummated) on ("+DATE+r")", sentence, re.I)
                if match:
                    when = iso(match[1])
                    require(when <= req["as_of"][:10], "不能提前认定交割")
                    mark("closed_at", when, i)
    if len(motions) == len(decisions) == 1 and 0 < decisions[0]-motions[0] <= 8:
        mark("vote", "approved", motions[0], decisions[0])
    if signed is not None and "phase" not in updates and before["phase"] == "unknown":
        mark("phase", "signed", signed)
    if "offer_usd" in updates and before["offer_usd"] and Decimal(before["offer_usd"]) == Decimal(updates["offer_usd"]):
        updates["offer_usd"] = before["offer_usd"]
    terms = dict(before, **updates)
    changes = [dict(key=k, before=before[k], after=v) for k,v in terms.items() if v != before[k]]
    evidence = [e for e in old["evidence"] if e["field"] not in updates] if old else []
    refs.update({k:[i] for k,i in notes.items()})
    for key, group in refs.items():
        evidence.extend(dict(id=doc["id"], field=key, index=i, quote=opened[i]) for i in group)
    category = ("closed" if terms["phase"] in ("completed","terminated") else
                "candidate" if terms["phase"] == "signed" and terms["offer_usd"] else "pending")
    return dict(terms=terms, evidence=evidence, changes=changes, category=category,
                missing=[k for k,v in terms.items() if v in (None,"unknown") and k!="closed_at"]), refs

