"""Optional cash-offer checklist. No dependence on external books or lecture files."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RULES = [
    ("证券与对价", ["phase", "offer_usd"], "确认本期交易阶段以及每份证券对应的对价。"),
    ("审批", ["vote", "regulator"], "区分股东表决、监管审批和仍未满足的条件。"),
    ("日期", ["latest_date", "closed_at", "termination_right"], "核对签约、预期完成、实际交割和终止日。"),
    ("估值假设", ["offer_usd", "price_usd", "gross_spread_pct", "risks"], "列明估计依据及交易失败风险。"),
    ("后续披露", ["changes", "next_checks"], "将本期变更同尚需复核的事项分开记录。"),
]
CARD = dict(id="cash-review", scope="固定现金交易公告",
            checks=[item[2] for item in RULES], limits="仅核对披露事项，不提供交易建议。",
            rules=[dict(id=f"R{i:02}", topic=title, fields=fields)
                   for i, (title, fields, _) in enumerate(RULES, 1)])


def checklist(report):
    """A deterministic list of checks. A match only indicates availability of a field."""
    if report["category"] in ("failed","exclude"):
        return []
    terms=report["terms"]
    checks=[]
    for rule in CARD["rules"]:
        missing=[]
        sources=[]
        for key in rule["fields"]:
            if key=="termination_right":
                continue
            if key=="closed_at" and terms["phase"]!="completed":
                continue
            if key=="changes":
                continue
            if terms.get(key,report.get(key)) in (None,"unknown",[]):
                missing.append(key)
        for ev in report["evidence"]:
            if ev["field"] in rule["fields"]:
                sources.append(dict(field=ev["field"],id=ev["id"],index=ev["index"]))
        if rule["id"]=="R04":
            # The current interface contains no independent, evidenced failure valuation.
            missing.append("downside_basis")
        checks.append(dict(id=rule["id"],topic=rule["topic"],sources=sources,missing=missing))
    return checks


def apply_card(report):
    checks=checklist(report)
    report["method_checks"]=checks
    if report["category"]=="candidate" and any("downside_basis" in x["missing"] for x in checks):
        report["next_checks"].append("另查交易失败时的估值依据，当前资料不足以量化下行。")
    return report
