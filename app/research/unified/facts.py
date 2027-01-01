"""English fixed-cash disclosures. Dates and states are accepted only with source spans."""
import calendar
from collections import defaultdict
from copy import deepcopy
from datetime import date
from decimal import Decimal
import re

from common.bridge import require
from ..evidence import BLANK
from ..offline import SIGN, RESULTS
from ..tracking.facts import DATE, DONE, MONEY, TERMINATED, UNCERTAIN, iso
from ..votes import vote_results

QUERY = ["merg", "acqui", "cash", "share", "proposal", "regulatory", "results", "request",
         "consummat", "clos", "waiting period", "in stock", "transaction", "exchange ratio", "agreement", "approvals", "terminat", "all-stock", "stock-for-stock", "letter of intent", "offer"]
INTENT = r"non[- ]binding (?:acquisition |indicative |preliminary |merger )?(?:proposal|offer|letter|bid|expression)|preliminary (?:proposal|offer)|letter of intent|indicative offer|unsolicited proposal"
MIXED = (r"in cash (?:and|or|plus)\s+(?:\d|stock|shares|a fraction|an? (?:amount|number|combination))"
         r"|cash (?:and|or) (?:shares|stock)|all[- ]stock (?:deal|transaction|merger)|stock[- ]for[- ]stock"
         r"|(?:holder.s|stockholder.s|shareholder.s) election|cash (?:plus|and|or) (?:an? )?(?:contingent value right|cvr)|per share in (?:shares of |common )?stock|in cash and (?:the right to receive )?(?:one|a) (?:share|contingent|cvr)|(?:elect|choose) (?:to receive )?(?:either )?cash"
         r"|exchange ratio of \d")
EXCLUDE_AMT = r"(?:exercise price|severance|termination fee|cash in lieu of fractional|option award|stock option|dissenting shares only)"
SIGNED = SIGN + (r"|\b(?:entered into|signed|executed) (?:a |an |the )?(?:definitive )?(?:acquisition|purchase) agreement"
                 r"|\b(?:agreement and plan of merger|merger agreement) (?:has been |was )?(?:signed|executed)\b")
PRICE = (r"\$\s*([\d,]+(?:\.\d+)?)\s*(?:"
         r"(?:in |all[- ])?cash (?:for (?:each|every)|per|a) (?:outstanding |common )?share\b"
         r"|(?:per|a) (?:common )?share (?:in |all[- ])?cash\b|in cash\b"
         r"|(?:per|a) (?:common )?share\b(?=[^.;]{0,60}(?:all[- ]cash|payable in cash)))")
STOP = UNCERTAIN + r"|\b(?:never|not|would|rumor|denied|may|proposed|will|subject to approval|intends? to|has yet to)\b"
NUM = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
WORD = "zero one two three four five six seven eight nine ten".split()
ORDINAL = "zeroth first second third fourth fifth sixth seventh eighth ninth tenth".split()


def number(s):
    return int(s) if s.isdigit() else (WORD.index(s) if s in WORD else ORDINAL.index(s))


def expected(sentence):
    if not re.search(r"\b(?:merger|transaction|acquisition|deal)\b", sentence, re.I):
        return None
    focus = re.search(r"(?:expect\w*|anticipat\w*|project\w*)[^.;]{0,110}?(?:clos(?:e|ing)|complet\w*|consummat\w*)"
                      r"|(?:clos(?:e|ing)|complet\w*|consummat\w*)[^.;]{0,70}?(?:expected|anticipated|projected)",sentence,re.I)
    if not focus or re.search(r"fiscal|not anticipated|not projected|termination date|outside date|no longer|not expect|may terminate|previously expected",sentence,re.I):
        return None
    rest=sentence[focus.end():][:104]
    if re.search(r"no earlier than|not before|after (?:the|[a-z])|earliest",rest,re.I):
        return None
    match=re.search(r"\b("+DATE+r")\b",rest,re.I)
    if match and not re.search(r"after |not before |earlier than ",rest[:match.start()],re.I):
        return iso(match[1])
    q = re.search(r"\b(?:(first|second|third|fourth|[1-4](?:st|nd|rd|th)) (?:calendar )?quarter|Q([1-4]))(?: of)? (20\d\d)\b",rest,re.I)
    if q:
        word=q[1] or q[2]
        month=3*(int(word[0]) if word[0].isdigit() else ORDINAL.index(word.lower()))
        year=int(q[3])
        return date(year,month,calendar.monthrange(year,month)[1]).isoformat()
    end=re.search(r"(?:end of|year[- ]end|second half of|first half of) (?:calendar (?:year )?)?(20\d\d)",rest,re.I)
    if end:
        return end[1]+("-06-30" if "first half" in end[0].lower() else "-12-31")
    return None


def extract(req,tools,selection=None):
    doc=req["visible"][-1]
    before=deepcopy(req["previous"]["terms"] if req["previous"] else BLANK)
    evidence=deepcopy(req["previous"]["evidence"] if req["previous"] else [])
    indices=tools.search(doc["id"],QUERY,limit=100)
    truncated=tools.trace[-1]["truncated"]
    if truncated:
        # Keep long filings searchable. The wire receives only the bounded selection.
        indices=[i for i,p in enumerate(doc["passages"]) if any(t in p.lower() for t in QUERY)]
        tools.trace.append(dict(tool="scan_remaining",count=len(indices),id=doc["id"]))
    refs,updates,notes={}, {}, {}
    if selection is not None:
        # Safety vetoes cover the full current document, even if the model omitted a clause.
        for i in indices:
            line=doc["passages"][i]
            for name,pattern in (("mixed",MIXED),("intent",INTENT)):
                if re.search(pattern,line,re.I):
                    notes.setdefault(name,i)
        indices=sorted(selection)
    titles,results=defaultdict(set),defaultdict(list)
    signed=None
    opened={}
    def record(field,value,*ids):
        if field=="offer_usd" and field in updates and Decimal(value)==Decimal(updates[field]):
            return
        require(field not in updates or updates[field]==value,"同一公告中存在冲突的"+field+"，需要人工核对")
        if field in updates and refs[field]==list(ids):
            return
        updates[field]=value
        refs[field]=list(ids)

    for i in indices:
        p=tools.passage(doc["id"],i) if selection is None else selection[i]
        opened[i]=p
        for name,pattern in (
            ("intent",INTENT),("mixed",MIXED),("earnings",RESULTS),
            ("conditions",r"subject to (?:customary )?(?:closing )?conditions|applicable waiting period"),
            ("termination_right",r"may (?:be )?terminate|outside date|termination date"),
            ("outstanding",r"(?:had|have|has) not (?:yet )?(?:received|obtained) regulatory approval"),
        ):
            if re.search(pattern,p,re.I):
                notes.setdefault(name,i)
        for result,_ in vote_results(p):
            record("vote",result,i)
        for s in re.split(r"(?<=[.?!])\s+(?=[A-Z(])",p):
            def has(pattern):
                return re.search(pattern,s,re.I)
            if has(SIGNED) and not has(r"non.binding|\b(?:will|would|could|may|to be|expected to be|plans? to be) (?:signed|executed)|(?:not|never|if|unless|may have|would have|whether|denied)\b.{0,80}(?:entered into|signed|executed)"):
                signed=i
            if not has(EXCLUDE_AMT+r"|cash dividend|dividend of|preferred (?:stock|shares?)|\b(?:per|each) (?:warrant|unit)\b") and not has(r"\b(?:not|never|no longer)\b.{0,60}(?:receive|entitled|converted|payment)"):
                for m in list(re.finditer(PRICE,s,re.I))+list(re.finditer(MONEY,s,re.I)):
                    if not has(r"\bshares?\b|per[- ]share"):
                        continue
                    if has(r"\b(?:each|per|a)[ -](?:outstanding |common )?share\b|each of (?:the )?.{0,65}shares of common stock"):
                        amount=Decimal(m[1].replace(",",""))
                        if amount>0:
                            record("offer_usd",str(amount),i)
            title=has(r"^\s*(?:proposal (?:no\.? )?("+NUM+r")\s*[:.\-–]|\((\d+)\)|(\d+)\.)\s*(?:the )?(?:proposal to )?"
                      r"(?:adopt(?:ion)?|approv(?:al|e))(?: and approval)?(?: of)? (?:the )?(?:agreement and plan of merger|merger agreement)\b")
            if title and not has(r"advisory|compensation|adjourn|golden parachute"):
                titles[number(next(v.lower() for v in title.groups() if v))].add(i)
            result=has(r"^\s*(?:proposal (?:no\.? )?("+NUM+r")|(?:the )?(first|second|third|fourth|fifth)(?: and (?:second|third|fourth|fifth))? proposals?) (?:was |were |has been )?(approved|adopted|rejected|not approved)\b")
            if result and not has(r"by (?:the )?board"):
                results[number((result[1] or result[2]).lower())].append((i,"approved" if result[3].lower() in ("approved","adopted") else "rejected"))
            if not has(UNCERTAIN) and not has(r"\b(?:not|never|would|may|potential|possible|should)\b"):
                if has(r"second request (?:has |will )?extend(?:ed|s)? (?:the )?(?:applicable )?waiting period|waiting period (?:has been|was) extended"):
                    record("regulator","extended",i)
                if has(r"all (?:required|necessary|applicable) regulatory approvals (?:have been|were) (?:received|obtained)|received all (?:required|necessary) regulatory approvals"):
                    record("regulator","cleared",i)
            window=expected(s)
            if window:
                record("latest_date",window,i)
            if has(STOP):
                continue
            if has(TERMINATED+r"|\b(?:mutually )?agreed to terminate the merger agreement\b"):
                record("phase","terminated",i)
            completed=has(DONE+r"|\bmerger (?:has been |was )?completed\b|(?:transaction|acquisition) (?:has |was )?closed\b")
            on=has(r"\b(?:consummation|consummated|closed|completed) on ("+DATE+r")")
            if completed or (on and (has("merger|acquisition") or has(r"\bconsummation on\b"))):
                record("phase","completed",i)
                start=has(r"^On ("+DATE+r")(?=,| \((?:the )?[“\"]?Closing Date)")
                if on or start:
                    when=iso((on or start)[1])
                    require(when<=req["as_of"][:10],"不能提前认定交割")
                    record("closed_at",when,i)
    for n,group in titles.items():
        for y,status in results[n]:
            eligible=[x for x in group if x<=y<=x+15]
            if len(eligible)==1:
                record("vote",status,eligible[0],y)
    barrier=any(k in notes for k in ("mixed","intent"))
    if signed is not None and "phase" not in updates and before["phase"]=="unknown" and "intent" not in notes:
        record("phase","signed",signed)
    if barrier:
        updates.pop("offer_usd",None)
        refs.pop("offer_usd",None)
    if "offer_usd" in updates and before["offer_usd"] and Decimal(before["offer_usd"])!=Decimal(updates["offer_usd"]):
        source=opened[refs["offer_usd"][0]]
        require(re.search(r"amend|revis|increas|decreas|reduc|raise|new consideration", source, re.I),
                "新旧对价不一致且未找到修订依据，请人工核查")
    if "offer_usd" in updates and before["offer_usd"] and Decimal(before["offer_usd"])==Decimal(updates["offer_usd"]):
        updates["offer_usd"]=before["offer_usd"]
    terms=dict(before,**updates)
    stale=bool(req["previous"] and req["previous"].get("cash_on_hold") and "offer_usd" not in updates)
    category="pending"
    if terms["phase"] in ("completed","terminated"):
        category="closed"
    elif "mixed" in notes and not req["previous"]:
        category="exclude"
    elif not barrier and not stale and terms["phase"]=="signed" and terms["offer_usd"]:
        category="candidate"
    elif not req["previous"] and not updates and "earnings" in notes and not barrier and not truncated:
        category="exclude"
    evidence=[e for e in evidence if e["field"] not in updates]
    refs.update({k:[v] for k,v in notes.items()})
    for field,group in refs.items():
        for i in dict.fromkeys(group):
            quote=opened.get(i)
            if field in ("intent","mixed") or not quote:
                quote=tools.passage(doc["id"],i)
            evidence.append(dict(field=field,id=doc["id"],index=i,quote=quote))
    changes=[dict(key=k,before=before[k],after=v) for k,v in terms.items() if v!=before[k]]
    missing=[k for k,v in terms.items() if v in (None,"unknown") and k!="closed_at"]
    return dict(category=category,terms=terms,changes=changes,evidence=evidence,missing=missing,cash_on_hold=stale or barrier),refs

