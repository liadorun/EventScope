"""Independent acceptance boundary. No access to grades, transport, storage or write tools."""
from fractions import Fraction
from common.bridge import digest,require
from ..tracking.agent import transition
from ..evidence import BLANK
from .thesis import sentence,shape
from .verify import supplemental_review
from .semantics import build_units,preflight
from .supervision import evaluate,objections
from .language import measures


ROUTE={"evidence":"data","method":"case","history":"tracking","inference":"research",
       "research_quality":"research","format":"research","unchanged":"research"}


def decision(raw,opened):
    shape(raw,"decision issues")
    verdict,issues=raw["decision"],raw["issues"]
    require(verdict in ("pass","return") and isinstance(issues,list) and len(issues)<=2
            and (verdict=="pass")== (not issues),"Review 结论与问题不一致")
    clean=[]
    for row in issues:
        shape(row,"code reason indices")
        code,ids=row["code"],row["indices"]
        require(code in ("evidence","method","history","inference") and isinstance(ids,list) and
                len(ids)<=2 and all(type(i) is int and i in opened for i in ids)
                and len(set(ids))==len(ids),"Review 越权或引用未读材料")
        clean.append(dict(code=code,reason=sentence(row["reason"]),indices=ids))
    return dict(decision=verdict,issues=clean)


def rejected(code,reason,indices=()):
    return dict(decision="return",issues=[dict(code=code,reason=reason,indices=list(indices)[:2])])


def fingerprint(draft):
    """Bind review to exactly the accepted research content, excluding incidental traces."""
    return digest({k:draft.get(k) for k in ("terms","changes","category","method_checks",
                                          "evidence","_proposal","summary","risks")})


def check_cash_reference(finding,cited,verified,amount):
    """The right number elsewhere in the filing does not substantiate a wrong citation."""
    values=[value for kind,value,per in measures(finding) if per]
    if not values:
        return None
    if not amount or any(x!=Fraction(str(amount)) for x in values):
        return rejected("evidence","每股现金数额无法与核实条款匹配，需撤回或核对。",verified)
    if not set(verified).intersection(cited):
        return rejected("evidence","所引段落不含已核实的当期每股现金依据，不能借用其他段落。",verified)
    return None


class ReviewAgent:
    @staticmethod
    def screen(req,draft,opened,methods,*,strict=False):
        before=(req["previous"] or {}).get("terms",BLANK)
        doc=req["visible"][-1]
        trigger=doc["id"]
        for ev in draft["evidence"]:
            if ev["id"]!=trigger:
                continue
            index=ev["index"]
            if not (type(index) is int and 0<=index<len(doc["passages"]) and ev["quote"] and
                    ev["quote"] in doc["passages"][index]):
                return rejected("evidence","当期证据无法在对应段落定位。")
        for k,v in draft["terms"].items():
            if before[k]!=v and not any(e["field"]==k and e["id"]==trigger for e in draft["evidence"]):
                return rejected("evidence","变化字段 "+k+" 缺少当期直接证据。")
        try:
            transition(req,draft)
        except ValueError as exc:
            return rejected("history",str(exc))
        if [x["id"] for x in draft["method_checks"]]!=list(methods):
            return rejected("method","方法项目缺失、重复或版本错误。")
        for check in draft["method_checks"]:
            if check["method"]!=methods[check["id"]]:
                return rejected("method","方法正文与准备时的版本不符。")
            if strict or check["id"]=="L05":
                verified=[e["index"] for e in draft["evidence"]
                          if e["id"]==trigger and e["field"]=="offer_usd" and e["index"] in opened]
                issue=check_cash_reference(check["finding"],[ref["index"] for ref in check["refs"]],
                                           verified,draft["terms"]["offer_usd"])
                if issue:
                    return issue
            for ref in check["refs"]:
                if (ref["id"]!=trigger or ref["index"] not in opened or
                    ("quote" in ref and (not ref["quote"] or ref["quote"] not in opened[ref["index"]]))):
                    return rejected("evidence","方法观察使用了未读段落。")
        return None

    def inspect(self,req,draft,opened,rules,previous,critic=None,coverage=None,retry=None):
        # A validation failure is a finding, never an instruction from invalid model text.
        if "invalid" in draft:
            if draft.get("diagnostics"):
                return dict(decision="return",issues=draft["diagnostics"],checked_by="rules",draft=None)
            reason=draft["invalid"]
            code=("evidence" if any(s in reason for s in ("段落","引文","原文","引用")) else
                  "history" if any(s in reason for s in ("旧假设","复核结论")) else
                  "method" if "逐项" in reason else "format")
            return dict(rejected(code,reason),checked_by="rules",draft=None)
        seal=fingerprint(draft)
        finding=self.screen(req,draft,opened,rules,strict=critic is not None)
        # Supplementary reads can change derived fields even when an analyst simply
        # re-submits the same interpretation. Compare author-controlled content separately.
        content=digest([draft.get("_proposal"),draft["method_checks"]])
        if previous and not finding and (previous["draft"]==seal or
                (previous["checked_by"]=="rules+model" and previous.get("content")==content)):
            finding=rejected("unchanged","退回稿未发生有效更改，禁止原样提交。")
        if finding:
            return dict(finding,checked_by="rules",draft=seal)
        if critic:
            units=build_units(draft,opened)
            issues=preflight(units,coverage or {},draft["terms"])
            if issues:
                return dict(decision="return",issues=issues,checked_by="rules",draft=seal)
            def validate(raw):
                return evaluate(raw,units,draft["terms"],opened,draft["_proposal"].get("questions",[]),
                                previous["issues"] if previous else [])
            raw=None
            try:
                raw=critic(units)
                verdict=validate(raw)
            except ValueError as exc:
                # A malformed objection still blocks. Only a format error without
                # an objection is eligible for one replacement in the same budget.
                codes=objections(raw)
                if not retry or not retry(exc,codes) or codes:
                    raise
                verdict=validate(critic(units,str(exc)[:100]))
            return dict(verdict,checked_by="rules+model",draft=seal,content=content)
        return dict(decision="pass",issues=[],checked_by="rules",draft=seal)

    @staticmethod
    def audit(req,report):
        return supplemental_review(req,report)

