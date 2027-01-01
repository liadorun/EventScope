"""Local checks made after the model's selections, never another model call."""
import re
from datetime import datetime

from ..evidence import EvidenceTools
from ..tracking.audit import review
from ..tracking.facts import DATE

TITLE = re.compile(
    r"^(?:proposal\s+(?:no\.?\s*)?\d+\s*[:.\-]|\(?\d+[.)])\s*"
    r"(?:proposal to |the )?(?:adoption and approval|approval and adoption|adoption|approval|approve|adopt)"
    r"(?: of)? (?:the )?(?:merger agreement|agreement and plan of merger)\s*[:.]?$",re.I)
OUTSIDE = re.compile(
    r"(?:merger agreement|agreement and plan of merger|agreement).{0,150}?\bmay be terminated\b"
    r".{0,160}?\bif\b.{0,100}?\b(?:merger|transaction|closing)\b.{0,45}?"
    r"\b(?:not (?:been )?(?:consummated|completed|occurred)|has not closed|does not occur) "
    r"(?:on or before|by) ("+DATE+r")\b",re.I)
FEE = re.compile(r"\btermination fee (?:of |equal to )?\$\s*[0-9]", re.I)


def additional_table(doc,tools):
    """Support spaced separator cells and explicit dash in a broker non-votes column."""
    lines=doc["passages"]
    hits=tools.search(doc["id"],["proposal","adopt","approve"],limit=100)
    matches=[i for i in hits if TITLE.fullmatch(lines[i].strip())]
    if len(matches)!=1 or matches[0]+2>=len(lines):
        return
    refs=list(range(matches[0],matches[0]+3))
    title,header,values=[tools.passage(doc["id"],i) for i in refs]
    def cells(s):
        return [v.strip() for v in s.split("|") if v.strip()]
    cols=cells(header.casefold())
    raw=cells(values)
    valid=["for","against","abstain"]
    if cols not in (valid,valid+["broker non-votes"]) or len(raw)!=len(cols):
        return
    if len(raw)==4 and raw[-1] in ("-","—","–"):
        # A dash stays unknown. Do not use it as a numeric zero.
        raw=raw[:3]
    if not all(re.fullmatch(r"\d{1,3}(?:,\d{3})+|\d+",x) for x in raw):
        return
    counts=[int(v.replace(",","")) for v in raw]
    if not sum(counts):
        return
    return dict(title=title,refs=refs,counts=counts,total=sum(counts),
                broker_dash=len(cols)!=len(counts))


def supplemental_review(req,report):
    audit=review(req,report)
    doc=req["visible"][-1]
    if doc["kind"]!="filing":
        return audit
    tools=EvidenceTools(req)
    notes=audit["notes"]
    audit["amendments"]={}
    def cite(i):
        if i not in audit["refs"]:
            audit["refs"].append(i)
    def correct(k,finding,gap,refs):
        audit["amendments"][k]=dict(finding=finding,gap=gap,refs=refs)
        audit["overrides"][k]=finding
    def refs(indices):
        return [dict(id=doc["id"],index=i) for i in dict.fromkeys(indices)]

    if any(x["key"]=="vote" for x in report["changes"]):
        table=audit.get("ballot")
        if not table:
            table=additional_table(doc,tools)
            if table:
                audit["ballot"]=table
                for i in table["refs"]:
                    cite(i)
                totals=[]
                for i in tools.search(doc["id"],["shares were represented"],limit=100):
                    m=re.search(r"\b([\d,]+) shares were represented (?:at|in)\b",doc["passages"][i],re.I)
                    if m and m[1].replace(",","").isdigit():
                        totals.append((i,int(m[1].replace(",",""))))
                if len(totals)==1:
                    i,represented=totals[0]
                    cite(i)
                    table["represented"]=represented
                    if not table["broker_dash"]:
                        table["difference"]=table["total"]-represented
                        if table["difference"]:
                            audit["needs_review"]=True
                            notes.append(f"表内票数合计与出席股数相差 {abs(table['difference']):,} 股，保留原数待核。")
        if table:
            counts=table["counts"]
            label="、".join(f"{name} {n:,} 股" for name,n in zip(("赞成","反对","弃权","经纪商未投票"),counts))
            text="合并议案投票表列明"+label+"。"
            if table.get("broker_dash"):
                text+="经纪商未投票栏为横线，保留原样。"
            text+="会议出席比例不能用作赞成比例。"
            audit["vote_note"]=text
            verdict="通过" if report["terms"]["vote"]=="approved" else "未通过"
            ids=[e["index"] for e in report["evidence"] if e["id"]==doc["id"] and e["field"]=="vote"]
            correct("L02","公告明确股东表决"+verdict+"。"+text,
                    "两处股数不一致，需核实。" if audit.get("needs_review") else "仍须独立核对其他交割条件。",
                    refs(ids+table["refs"]))
    for i in tools.search(doc["id"],["may be terminated"],limit=100):
        line=tools.passage(doc["id"],i)
        m=OUTSIDE.search(line)
        if not m or report["category"]=="closed":
            continue
        try:
            day=datetime.strptime(m[1],"%B %d, %Y").date().isoformat()
        except ValueError:
            continue
        cite(i)
        text=f"若截至 {day} 仍未完成，相关方在满足约定条件时可行使终止权。该日期不能作为预计交割日。"
        if "subject to extension" in line.lower():
            text+="条款另有延期安排。"
        notes.append(text)
        audit["outside_note"]=text
        correct("L04",text,"适用限制与实际进度须依据后续披露逐项核对。",refs([i]))
        break

    # Do not silently erase an earlier fee clause because a later vote filing does not repeat it.
    known=[]
    for item in report["evidence"]:
        if item["field"] in ("context","termination_right","fee_clause") and FEE.search(item["quote"]):
            known.append(dict(id=item["id"],index=item["index"]))
    if known and report["category"] not in ("closed","exclude"):
        correct("L03","可见材料中存在附条件的公司终止费条款。公司支付义务不能直接换算成股东的每股损失。",
                "仍缺独立估值依据，需核实终止费的全部触发条件。",known[:3])
    audit["trace"].extend(tools.trace)
    return audit
