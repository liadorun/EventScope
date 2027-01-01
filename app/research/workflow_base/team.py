"""Integration with the existing plan, transport, usage ledger and journal."""

from common.bridge import digest, require

from .delivery import deliver, held_labels, tracking_lines
from .memory import commit
from .sources import can_calculate
from .workflow import investigate
from .workspace import Workspace


def catalog():
    roles = {
        "master": ("提出开放问题，协调分歧", "可见资料与研究记忆", "分工和协调说明"),
        "data": ("核实披露、对象和例外", "公告原文", "事件解读与有依据的字段变化"),
        "case": ("检索本地案例库，说明类比的适用边界", "原文与案例目录", "案例启发和条目编号"),
        "tracking": ("回看原判断，逐项更新", "历史和本期材料", "跟踪意见与复盘"),
        "research": ("独立研究，回应核查", "原文与同事成果", "报告、依据与假设"),
        "review": ("对照原文独立核查", "送审稿与可见原文", "已核实内容和疑点"),
    }
    return {
        k: dict(
            name=label,
            instruction=roles[k][0],
            inputs=roles[k][1],
            outputs=roles[k][2],
            tools=jobs + ["request", "lookup", "advice"],
        )
        for k, label, jobs in (
            ("master", "研究协调", ["decide", "coordinate"]),
            ("data", "公告解读", ["select", "inspect"]),
            ("case", "案例学习", ["query", "retrieve", "compare", "reuse"]),
            ("tracking", "跟踪复盘", ["reflect", "commit"]),
            ("research", "投研分析", ["draft", "revise"]),
            ("review", "独立核查", ["inspect"]),
        )
    }


class Team:
    workflow = "workflow_base"
    catalog = staticmethod(catalog)
    planner = "model"

    def __init__(self, analyst):
        self.analyst = analyst
        self.workspace = None

    def filing(self, req, doc, tools, log, key):
        self.workspace = w = Workspace(self.analyst, req, log, key)
        investigate(w)
        tools.trace.append(
            dict(tool="read", id=doc["id"], indices=list(w.archive.opened), **w.coverage)
        )
        return deliver(w)

    def run(self, req, tracker=None):
        quote = req["visible"][-1]["kind"] == "quote"
        report = self.analyst.process(req, None if quote else self.filing)
        if report["category"] == "failed":
            return report
        if quote:
            prior = req["previous"] or {}
            report["missing"] = list(prior.get("missing", []))
            report["field_holds"] = dict(prior.get("field_holds", {}))
            if report["field_holds"]:
                report["summary"] += (
                    " 尚待核对的字段为 " + held_labels(report["field_holds"]) + "。"
                )
            if (
                report["category"] == "candidate"
                and can_calculate(report)
                and report["gross_spread_pct"] is not None
                and self.analyst.cfg["show_spread"]
            ):
                report["summary"] += (
                    f" 最新报价 {report['terms']['price_usd']} 美元，未扣费价差 {float(report['gross_spread_pct']):.2f}%。"
                )
        if (
            report["category"] != "candidate"
            or not self.analyst.cfg["show_spread"]
            or not can_calculate(report)
        ):
            report.update(scenario=None, gross_spread_pct=None)
            report["trace"] = [t for t in report["trace"] if t["tool"] != "scenario"]
        commit(req, report, self.workspace)
        if not quote:
            report["summary"] = "\n\n".join(
                [report["summary"], *tracking_lines(report["delivery"])]
            )
        return report

    def attach(self, req, report):
        w = self.workspace
        events = w.events if w else []
        status = (
            "blocked"
            if report["category"] == "failed"
            else report["delivery"]["status"]
            if w
            else "quote"
        )
        if status != "blocked":
            events.append(
                dict(
                    id=len(events) + 1,
                    parent=len(events) or None,
                    role="tracking",
                    job="commit",
                    reason="保存本期事件和研究版本",
                    round=w.round if w else 1,
                    inputs={},
                    output=dict(
                        head=report["memory"]["head"], sequence=report["memory"]["sequence"]
                    ),
                    status="ok",
                    source="local",
                )
            )
        team = dict(
            schema="team.v1",
            profile="agents",
            catalog_sha256=digest(self.catalog()),
            workflow=self.workflow,
            events=events,
            status=status,
            reading=w.coverage if w else {},
            diagnostics=w.archive.problems if w else [],
            checkpoints=w.checkpoints if w else [],
            reviews=w.reviews if w else [],
            submissions=w.submissions if w else [],
            author_drafts=w.drafts if w else [],
            author_replies=w.replies if w else [],
            delivery_sha256=digest(report.get("delivery")),
        )
        report["orchestration"] = dict(
            schema="dispatch.v1",
            team=team,
            planner="model" if w else "local",
            trigger=req["trigger_id"],
            policy=req["policy"]["id"],
            limit=self.analyst.cfg["calls_per_filing"] if w else 0,
            steps=[dict(action=e["job"], source=e["source"], role=e["role"]) for e in events],
        )
        report["trace"].append(dict(tool="master", receipt=digest(report["orchestration"])))


def verify(report):
    team = report["orchestration"]["team"]
    require(team["delivery_sha256"] == digest(report.get("delivery")), "交付记录不符")
    if team["reviews"]:
        receipt = team["reviews"][0]
        matching = [
            e
            for e in team["events"]
            if e["role"] == "review" and e["job"] == "inspect" and e["status"] == "ok"
        ]
        require(
            len(matching) == len(team["reviews"]) == len(team["submissions"]) == 1
            and receipt["draft"] == digest(team["submissions"][0])
            and team["submissions"][0]["report"] == team["author_drafts"][0],
            "初审稿不符",
        )
    if report.get("delivery"):
        require(team["status"] == report["delivery"]["status"], "交付状态不符")
        event = report["research"]["event"]
        if team["author_drafts"]:
            require(
                team["author_drafts"][-1]["summary"].strip() == event["judgment"]["view"]
                and report["memory"]["last_view"]["document"] == report["trigger_id"]
                and report["memory"]["history"][-1]["delivery"] == report["delivery"],
                "末稿与记忆不符",
            )
        else:
            require(event["judgment"] is None, "未撰稿不能更新观点")
