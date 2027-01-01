"""Single-writer, point-in-time tracking. The dispatcher can reuse the tracker's continuity and reconciliation checks."""
from copy import deepcopy
from pathlib import Path
from common.bridge import digest, read, require, validate_report
from ..agent import analyze
from ..evidence import BLANK, check_request
from ..learning.run import store
from .analyst import questions

LABEL = dict(phase="交易阶段",offer_usd="每股现金对价",vote="股东表决",regulator="监管进度",
             latest_date="预计完成上界",price_usd="可见报价",closed_at="实际交割日")
VALUE = dict(unknown="待核",signed="已签约",completed="已完成",terminated="已终止",
             approved="已通过",rejected="未通过",extended="等待期延长",cleared="已放行")


def describe(k,v):
    if v is None:
        return "未披露"
    if k in ("offer_usd","price_usd"):
        return "$"+v
    return VALUE.get(v, v)


def transition(req, report):
    old = req["previous"]
    before = old["terms"] if old else BLANK
    after = report["terms"]
    diff = {k:(before[k],after[k]) for k in LABEL if before[k]!=after[k]}
    changes = report["changes"]
    require(len(changes) == len(diff) and {x["key"]:(x["before"],x["after"]) for x in changes} == diff,
            "字段更新与上一有效报告不一致")
    for k in diff:
        require(any(e["field"]==k and e["id"]==req["trigger_id"] for e in report["evidence"]),
                "变更字段缺少当期证据")
    keep = [k for k in before if k not in diff and before[k] not in (None,"unknown")]
    failed = report["category"] == "failed"
    terminal = after["phase"] in ("completed","terminated")
    if failed:
        require(not diff, "分析失败不应改变条款")
        status, why = "retry","本期未通过，保持上次有效报告，等待同一材料重新处理。"
    elif terminal:
        status = after["phase"]
        why = ("已看到实际交割证据。停止常规跟踪，保留原始依据。" if status=="completed"
               else "协议已终止。此前的签约和表决仍是历史事实，原报价不再是可实现的现金流。")
    elif req["visible"][-1]["kind"] == "quote":
        status,why = "reprice","仅更新同一证券的报价与可计算价差，不修改审批或表决。"
    elif not old:
        status,why = "open","以当时可见证据建立第一份研究记录。"
    elif diff:
        status,why = "update","仅更新有本期原文支持的字段，其他已核实条款沿用。"
    else:
        status,why = "unchanged","本次未确认条款变化，保留上次有效判断。"
    prior = old.get("next_checks",[]) if old else []
    tasks = prior if failed else questions(after)
    resolved = [] if terminal else [x for x in prior if x not in tasks]
    retired = prior if terminal else []
    return dict(status=status, reason=why, previous_id=old["trigger_id"] if old else None, kept=keep,
                resolved=resolved, retired=retired, pending=tasks, active=not terminal,
                visible_ids=[d["id"] for d in req["visible"]],
                changed=[LABEL[k]+"　"+describe(k,a)+" → "+describe(k,b) for k,(a,b) in diff.items()])


class TrackingAgent:
    """Accept request.v1 incrementally or via bridge.replay. One snapshot per accepted public document."""
    def __init__(self, analyst, folder=None):
        self.analyst = analyst
        self.folder = Path(folder) if folder else None
        self.records = {}
        self.reused = 0
        self.version = digest(dict(config=analyst.config, card=analyst.pack, tracker="tracking-v1"))

    def check_history(self,req):
        """Validate continuity before a dispatcher can issue any paid work."""
        doc = check_request(req)
        old = req["previous"]
        if old:
            require(old.get("tracking",{}).get("version")==self.version, "跟踪历史配置不匹配")
            require(old["tracking"]["active"], "本事件已结案，新交易需建立独立事件流")
            require(len(req["visible"])>=2 and old["trigger_id"]==req["visible"][-2]["id"],
                    "上期处理未完成，请从缺失节点恢复")
        else:
            require(len(req["visible"])==1,"必须从首份材料逐期回放")
        return doc

    def reconcile(self,req,report):
        """Commit only evidenced deltas. The caller owns storage and publication."""
        doc,old,key = req["visible"][-1],req["previous"],digest(req)
        update = transition(req, report)
        update.update(version=self.version, parent=digest(old) if old else None, input=key)
        report["tracking"] = update
        report["trace"].append(dict(tool="tracking", action=update["status"], trigger=doc["id"],
                                    previous=update["previous_id"], changed=[x["key"] for x in report["changes"]]))
        if report["category"] != "failed":
            report["next_checks"] = update["pending"]
        return validate_report(req,report)

    def __call__(self, request):
        req = deepcopy(request)
        doc = self.check_history(req)
        identity = digest([self.version,req["policy"],req["visible"][0]["id"],doc["id"]])
        key = digest(req)
        path = self.folder/(identity+".json") if self.folder else None
        saved = self.records.get(identity)
        if saved is None and path and path.exists():
            saved = read(path)
        if saved is not None:
            require(saved["request"] == key and digest(saved["report"]) == saved["hash"],
                    "已处理的资料发生变化或历史损坏，请建立新版本重放")
            self.reused += 1
            return validate_report(req, deepcopy(saved["report"]))
        report = analyze(req,research=self.analyst)
        self.reconcile(req,report)
        if report["category"] != "failed":
            saved = dict(request=key, report=deepcopy(report), hash=digest(report))
            if path:
                store(path,saved)
            self.records[identity] = saved
        return validate_report(req, report)

