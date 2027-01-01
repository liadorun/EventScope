"""Automatic second pass on the current document only. Leave raw model records intact."""
import re
from common.bridge import digest, require, validate_report
from ..evidence import EvidenceTools
from ..research.ballot import read_ballot
from ..learning.run import store
from common.handoff import verify_feed

THREE = re.compile(r"^\d+\.\s*Proposal to (?:approve|adopt) the Merger Agreement\s*:\s*$",re.I)


def linked_vote(tools,doc):
    lines=doc["passages"]
    votes=read_ballot(tools,doc)
    if votes:
        return votes
    hits=tools.search(doc["id"],["proposal to approve","proposal to adopt"],limit=100)
    matches=[i for i in hits if THREE.fullmatch(lines[i])]
    if len(matches)!=1 or matches[0]+2>=len(lines):
        return None
    i=matches[0]
    refs=[i,i+1,i+2]
    name,head,data=[tools.passage(doc["id"],n) for n in refs]
    parts=lambda x:[p.strip() for p in x.split("|") if p.strip()]
    if [x.lower() for x in parts(head)]!=["for","against","abstain"]:
        return None
    cells=parts(data)
    if len(cells)!=3 or not all(re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)",c) for c in cells):
        return None
    counts=[int(c.replace(",","")) for c in cells]
    return dict(title=name,refs=refs,counts=counts,total=sum(counts))


def review(req,report):
    doc=req["visible"][-1]
    audit=dict(as_of=req["as_of"],report_sha256=digest(report),notes=[],refs=[],overrides={},trace=[])
    if doc["kind"]!="filing":
        return audit
    tools=EvidenceTools(req)
    notes=audit["notes"]
    def cite(i):
        if i not in audit["refs"]:
            tools.passage(doc["id"],i)
            audit["refs"].append(i)
    if any(x["key"]=="vote" for x in report["changes"]):
        table=linked_vote(tools,doc)
        if table:
            for i in table["refs"]:
                cite(i)
            counts=table["counts"]
            values="、".join(f"{k} {n:,}" for k,n in zip(("赞成","反对","弃权","经纪商未投票"),counts))
            notes.append(f"合并议案投票表列明{values}。该表独立于薪酬议案。")
            audit["ballot"]=table
            for i in tools.search(doc["id"],["constituting a quorum","shares were represented"],limit=100):
                line=doc["passages"][i]
                m=re.search(r"(?:a total of )?([\d,]+) shares (?:were represented at the special meeting|of capital stock, representing)",line,re.I)
                if m:
                    cite(i)
                    represented=int(m[1].replace(",",""))
                    difference=table["total"]-represented
                    table.update(represented=represented,difference=difference)
                    if difference:
                        audit["needs_review"]=True
                        notes.append(f"原文数字待核。议案票数合计为 {table['total']:,} 股，会议代表股数为 {represented:,} 股，"
                                     f"相差 {abs(difference):,} 股。保留两组数字，不推算赞成率。表决状态只依据明确的股东决议。")
                    else:
                        notes.append(f"票数合计 {table['total']:,} 股，与会议代表股数一致。")
            audit["overrides"]["L02"]=("原文披露了表决明细，但两处股数不一致。按公告决议确认表决状态，股数差异单独留待复核。"
                                       if audit.get("needs_review") else "原文有合并议案的投票明细，见本期补核原文。")
        for i in tools.search(doc["id"],["non-binding advisory","golden parachute"],limit=100):
            if "compensation" in doc["passages"][i].lower():
                cite(i)
                break
    if report["tracking"]["status"]=="terminated":
        audit["overrides"]["L02"]="保留当时的股东表决记录。终止公告不能单独确定此前表决的法律效力。"
        for i in tools.search(doc["id"],["board chair","chairman of the board"],limit=100):
            if re.search("stated|said|commented",doc["passages"][i],re.I):
                cite(i)
                notes.append("同一份公告另有董事会主席的表态。个人表态和董事会正式决议应分开。")
                break
        for i in tools.search(doc["id"],["had not received regulatory approval"],limit=100):
            cite(i)
            caution="协议已经终止。公告仅明确截至所述日期尚未收到监管批准，不能断言监管机构正式否决，或将其认作唯一终止原因。"
            notes.append(caution)
            audit["overrides"]["L04"]=caution
        audit["overrides"]["L05"]="原协议金额只作历史记录。终止后停止计算原交易的成功价差，后续估值研究需另立问题。"
    audit["trace"]=tools.trace
    return audit


def audit_feed(feed, path):
    histories,parents,records,exceptions={},{},{},{}
    for frame in verify_feed(feed)["frames"]:
        stream=frame["stream"]
        visible=histories.setdefault(stream,[])
        visible.append(frame["document"])
        req=dict(schema="request.v1",as_of=frame["as_of"],trigger_id=frame["trigger_id"],
                 visible=visible,previous=parents.get(stream),policy=feed["policy"])
        r=validate_report(req,frame["report"])
        reviewed=review(req,r)
        reviewed["prior_flags"]=list(exceptions.get(stream,[]))
        if reviewed.get("needs_review"):
            exceptions.setdefault(stream,[]).append(dict(id=frame["trigger_id"],difference=reviewed["ballot"]["difference"]))
        records[frame["trigger_id"]]=reviewed
        if r["category"]!="failed":
            parents[stream]=r
    snapshot=dict(schema="tracking_review.v1",source_sha256=digest(feed),model_calls=0,items=records)
    store(path,snapshot)
    return records

