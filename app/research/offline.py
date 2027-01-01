"""Conservative English patterns for document integration only. Never score as LLM output."""
import re
from copy import deepcopy
from decimal import Decimal
from common.bridge import digest, validate_report
from .book import apply_card
from .votes import vote_results
from .evidence import BLANK, CARD, EvidenceTools

QUERY = ["merger", "merged", "acquisition", "stockholder", "shareholder", "cash",
         "quarter", "financial results", "regulatory", "second request", "proposal",
         "termination", "voted", "clearance", "consummation", "agreement"]
SIGN = r"\b(?:entered into|executed|signed) (?:a |an |the )?(?:definitive )?(?:agreement and plan of merger|merger agreement)\b"
OFFER = r"(?:right to receive|converted into|entitled to receive)[^.;$]{0,80}\$([0-9]+(?:\.[0-9]+)?) (?:per (?:common )?share )?in cash\b"
TERMINATION = (r"(?:announced the termination of (?:its |the )?(?:definitive )?merger agreement"
               r"|(?:the )?merger agreement (?:was|has been) terminated)\b")
COMPLETE = r"(?:the merger (?:has |had )?closed|completed the acquisition of|the merger (?:was|has been) consummated)\b"
RESULTS = r"\b(?:announces?|reports?|reported)\b[^.]{0,90}\b(?:quarter|financial|quarterly|year)\b[^.]{0,35}\bresults\b"


def extract(doc, tools):
    """Return only supported changes in this document. Keep rule scope deliberately narrow."""
    found, notes = {}, {}
    idx = tools.search(doc["id"], QUERY, limit=100)
    for i in idx:
        text = tools.passage(doc["id"], i)
        def cite(key, m):
            return {"field":key,"id":doc["id"],"index":i,"quote":m.group(0)}
        def match(pattern):
            return re.search(pattern, text, re.I)

        for key, pattern in {
            "conditions":r"subject to (?:certain )?(?:customary )?conditions[^.;]{0,410}",
            "antitrust":r"(?:under certain )?antitrust laws[^;]{0,260}",
            "termination_right":r"may be terminated[^.]{0,190}?(?:month periods|(?:19|20)[0-9]{2}(?!, which)|(?=[.]))",
            "intent":r"non[- ]binding (?:preliminary )?(?:proposal|offer|letter of intent)",
            "earnings":RESULTS,
            "mixed":r"\bin cash (?:and|plus) (?:[0-9.]+|shares|stock)\b",
        }.items():
            m = match(pattern)
            if m:
                notes.setdefault(key,cite(key,m))
        m = match(SIGN)
        if m and not match(r"(?:not|may have|would have|if .{0,55}) (?:entered into|signed|executed)"):
            found.setdefault("phase",("signed",cite("phase",m)))
        m = match(OFFER)
        if m and Decimal(m.group(1)) > 0 and not match(r"termination fee|severance|option award|(?:not|never) (?:be )?(?:converted into|entitled to receive)"):
            found.setdefault("offer_usd",(m.group(1),cite("offer_usd",m)))
        votes=list(vote_results(text))
        if len({value for value,_ in votes})==1:
            value,vote=votes[0]
            found["vote"]=(value,cite("vote",vote))
        m = match(r"second request extends the waiting period")
        if m:
            found["regulator"]=("extended",cite("regulator",m))
        m = match(r"all (?:required|necessary) regulatory approvals (?:have been|were) (?:received|obtained)")
        if m:
            found["regulator"]=("cleared",cite("regulator",m))
        for pattern,value in ((COMPLETE,"completed"),(TERMINATION,"terminated")):
            m = match(pattern)
            if m and not match(r"\b(?:if|unless|whether|assuming)\b"):
                found["phase"]=(value,cite("phase",m))
    if ("intent" in notes and "phase" not in found) or "mixed" in notes:
        found.pop("offer_usd",None)
    return found,notes


def offline_report(request):
    tools = EvidenceTools(request)
    doc = request["visible"][-1]
    prev = request["previous"]
    before = deepcopy(prev["terms"] if prev else BLANK)
    terms = deepcopy(before)
    evidence = deepcopy(prev["evidence"] if prev else [])
    notes = {}
    if doc["kind"]=="quote":
        found={"price_usd":(doc["price"],dict(field="price_usd",id=doc["id"],index=None,quote=doc["price"]))}
    else:
        found,notes=extract(doc,tools)

    for key,(value,citation) in found.items():
        terms[key]=value
        evidence=[ev for ev in evidence if ev["field"]!=key]+[citation]
    # An ungrounded label inherited from a teaching fixture is not proof of signing.
    if terms["phase"]=="signed" and not any(ev["field"]=="phase" and
            re.search(SIGN,ev["quote"],re.I) for ev in evidence):
        terms["phase"]="unknown"
        evidence=[ev for ev in evidence if ev["field"]!="phase"]
    for field,citation in notes.items():
        evidence=[ev for ev in evidence if ev["field"]!=field]+[citation]
    flags={e["field"] for e in evidence}
    closed=terms["phase"] in ("completed","terminated")
    truncated=any(step.get("truncated",False) for step in tools.trace)
    if truncated:
        category="pending"
    elif closed:
        category="closed"
    elif "mixed" in flags:
        category="pending"
    elif terms["phase"]=="signed" and terms["offer_usd"] and terms["vote"]!="rejected":
        category="candidate"
    elif flags=={"earnings"} and not terms["offer_usd"] and terms["phase"]=="unknown":
        category="exclude"
    else:
        category="pending"
    changes=[dict(key=k,before=before[k],after=v) for k,v in terms.items() if before[k]!=v]
    words = []
    if category=="closed":
        words.append("已披露交易终止" if terms["phase"]=="terminated" else "已披露交易完成")
    elif category=="exclude":
        words.append("该披露为业绩信息，当前规则未找到固定现金收购证据")
    elif category=="candidate":
        if terms["vote"]=="approved":
            words.append("股东已通过合并协议")
        words.append(("沿用" if prev and before["offer_usd"]==terms["offer_usd"] else "已核到签约及")+
                     "每股 "+terms["offer_usd"]+" 美元的现金对价")
    else:
        words.append("当前证据不足以列为已签约的固定现金收购")
    risks,checks=[],[]
    if truncated:
        checks.append("命中段落超过检索上限，需补读全文")
    if category in ("pending","candidate"):
        if terms["offer_usd"] is None:
            checks.append("核对目标普通股固定现金对价")
        if terms["phase"]=="unknown":
            checks.append("补查正式签约文件")
        if terms["vote"]=="unknown":
            checks.append("核对目标公司股东表决结果")
        if terms["vote"]=="rejected":
            risks.append("表决未通过，需另查后续处置")
        if terms["regulator"]!="cleared":
            words.append("监管放行尚未得到证实")
            risks.append("监管等待期延长" if terms["regulator"]=="extended" else "监管事项仍待核实")
            checks.append("查找监管决定或等待期届满的披露")
        if "termination_right" in flags:
            risks.append("协议中的可终止日不能当成预计完成日，也不能视为已终止")
        if "mixed" in flags:
            checks.append("复核是否存在股票或其他混合支付")
        if terms["latest_date"] is None:
            checks.append("查找公司明确给出的预计交割窗口")
        if terms["price_usd"] is None:
            checks.append("缺少当时可见报价，暂不计算毛价差")
    spread=None
    if category=="candidate" and terms["price_usd"]:
        spread=str((Decimal(terms["offer_usd"])/Decimal(terms["price_usd"])-1)*100)
        tools.trace.append(dict(tool="gross_spread_pct",offer=terms["offer_usd"],
                                price=terms["price_usd"],result=spread))
    missing=[k for k,v in terms.items() if v in ("unknown",None) and k!="closed_at"] if checks else []
    report=dict(schema="report.v1",trigger_id=doc["id"],mode="offline_rules",category=category,
                summary="。".join(words)+"。",terms=terms,evidence=evidence,changes=changes,
                risks=risks,missing=missing,next_checks=checks,trace=tools.trace,
                usage={"calls":0,"tokens":0},gross_spread_pct=spread,
                meta={"engine":"offline-en-v0.1","card_sha256":digest(CARD),
                      "policy_sha256":digest(request["policy"]),"policy_applied":False,
                      "visible_sha256":digest(request["visible"])})
    return validate_report(request,apply_card(report))
