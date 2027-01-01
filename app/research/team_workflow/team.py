"""One research run. The investor's narrative and the experimental export are independent."""

from copy import deepcopy

from ..evidence import BLANK
from ..workflow_base.delivery import deliver, tracking_lines, source_note
from ..workflow_base.memory import commit
from ..workflow_base.team import Team as BaseTeam, catalog as base_catalog
from ..workflow_base.workflow import investigate
from . import cash
from .workspace import Workspace


def catalog():
    roles = base_catalog()
    for role in roles.values():
        role["tools"].append("calculate")
    roles["data"]["outputs"] = "原文解读与证据，可选实验输出"
    roles["data"]["tools"].append("extract")
    roles["research"]["tools"].append("intake")
    return roles


def quote_update(req):
    doc = req["visible"][-1]
    old = req["previous"] or {}
    before = old.get("terms", BLANK)
    price = doc["price"]
    evidence = [e for e in old.get("evidence", []) if e["field"] != "price_usd"]
    evidence.append(dict(field="price_usd", id=doc["id"], index=None, quote=price))
    changes = (
        []
        if price == before["price_usd"]
        else [dict(key="price_usd", before=before["price_usd"], after=price)]
    )
    summary = f"本次仅更新同股报价，每股 {price} 美元。"
    if old.get("export_status") in ("incomplete", "needs_check"):
        summary += "上期实验条款仍待核实，历史金额仅供回查。"
    return dict(
        terms=dict(before, price_usd=price),
        evidence=evidence,
        changes=changes,
        category=old.get("category", "pending"),
        field_holds=old.get("field_holds", {}),
        summary=summary,
        export_status=old.get("export_status", "not_requested"),
        event_research=dict(tags=old.get("event_research", {}).get("tags", [])),
        method_checks=[],
        **{k: old.get(k, []) for k in ("risks", "missing", "next_checks")},
    )


def publish(w):
    fields, category = cash.projection(w)
    notes = w.notes()
    for name, refs in (
        ("event", notes["sources"]),
        ("change", [r for c in notes["changes"] for r in c["sources"]]),
    ):
        for ev in w.archive.evidence(name, refs):
            if ev not in fields["evidence"]:
                fields["evidence"].append(ev)
    # The shared renderer handles reviews, exchanges, drafts, assumptions and references.
    data = deliver(w, projection=fields, public_category=category)
    data.update(event_research=notes, export_status=w.export_status)
    lines = [data["summary"]]
    if any(g["reason"] == "library_unavailable" for g in w.gaps):
        lines.append("未能读取本地案例库，本期未使用案例对照。")
    if not notes["body"] and w.case.get("summary"):
        lines.append("案例员意见（未经整稿核查）　" + str(w.case["summary"]))
    if notes["event"] and notes["body"]:
        lines.append("数据员解读　" + notes["event"] + source_note(notes["sources"]))
    for observation in notes["observations"]:
        lines.append("数据员观察　" + observation["text"] + source_note(observation["sources"]))
    for change in notes["changes"]:
        lines.append("跟踪员记录的变化　" + change["text"] + source_note(change["sources"]))
    if notes["body"] and not data["delivery"]["report_sources"]:
        lines.append("正文未附可自动定位的出处，请对照原文核实。")
    if w.archive.problems:
        lines.append("部分来源或记录未能自动对应，请复核相关原文。")
    if w.export_status in ("incomplete", "needs_check"):
        lines.append("现金实验字段待核，保留的旧值仅供回查。")
    data["summary"] = "\n\n".join(lines)
    return data


class Team(BaseTeam):
    workflow = "team_workflow"
    catalog = staticmethod(catalog)

    def filing(self, req, doc, tools, log, key):
        self.workspace = w = Workspace(self.analyst, req, log, key)
        if self.analyst.offline:
            w.gap("research", "offline_only")
            data = publish(w)
            data["summary"] = "离线接线检查。已接收本期材料，未调用模型，未形成研究判断。"
            return data
        investigate(w)
        data = publish(w)
        tools.trace.append(
            dict(tool="read", id=doc["id"], indices=list(w.archive.opened), **w.coverage)
        )
        return data

    def run(self, req, tracker=None):
        report = self.analyst.process(
            req, self.filing, quote_job=quote_update, include_scenario=False
        )
        if report["category"] == "failed":
            return report
        cfg = self.analyst.cfg
        report.update(
            scenario=None,
            gross_spread_pct=None,
            category_scope="fixed_cash" if cfg["cash_experiment"] else "not_requested",
        )
        if cfg["cash_experiment"] and cfg["show_spread"]:
            cash.spread(req, report)
        commit(req, report, self.workspace)
        if self.workspace:
            report["summary"] = "\n\n".join(
                [report["summary"], *tracking_lines(report["delivery"])]
            )
        return report


def study_fields(frame):
    r = frame["report"]
    return dict(
        event_research=deepcopy(r.get("event_research")),
        category_scope=r.get("category_scope"),
        export_status=r.get("export_status"),
        extractions=[
            e["output"] for e in r["orchestration"]["team"]["events"] if e["job"] == "extract"
        ],
    )
