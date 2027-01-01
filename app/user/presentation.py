"""Teacher-facing replay, limited to observed steps and explicitly public report fields."""

from .storage import ensure
from .timeline import record_for, subset
from .research import public_report

ROLES = {
    "master": "Master · 研究协调",
    "data": "公告解读",
    "case": "案例学习",
    "tracking": "跟踪复盘",
    "research": "投研分析",
    "review": "内部审稿",
}
JOBS = {
    "decide": "分配研究任务",
    "query": "提出检索问题",
    "retrieve": "检索案例资料",
    "compare": "比较案例与当期条件",
    "reflect": "对照历史判断",
    "draft": "提交初稿",
    "revise": "回应审稿意见",
    "intake": "整理需回应的疑问",
    "coordinate": "归纳意见与分歧",
    "commit": "保存跨期记录",
    "reuse": "复用前期案例记录",
    "lookup": "补查可见材料",
    "consult": "咨询其他岗位",
    "calculate": "执行计算",
}


def presentation(state, report_id):
    row = record_for(state, report_id)
    ensure(row["origin"] != "question", "个人补查仅限本人在研究记录里查看。")
    v = public_report(row["frame"])
    delivery = v["delivery"]
    parts = {
        ("data", "inspect"): v["observations"],
        ("tracking", "reflect"): v["recap"],
        ("review", "inspect"): delivery.get("exchanges"),
        ("research", "revise"): delivery.get("exchanges"),
        ("master", "coordinate"): subset(delivery, "note differences unclassified"),
        ("tracking", "commit"): v["changes"],
    }
    steps = []
    for item in v["steps"]:
        role, job = item["role"], item["job"]
        title = JOBS.get(job, "研究步骤")
        if job == "inspect":
            title = "核对原文和证据" if role == "review" else "解读公告"
        card = dict(item, role_name=ROLES.get(role, "研究团队"), title=title)
        # Jump to public material, never raw event outputs or a reconstructed model narrative.
        result = parts.get((role, job))
        if item["status"] == "ok" and result:
            card["public_detail"] = result
        steps.append(card)
    return dict(
        screen="process",
        recorded_playback=bool(row["frame"].get("recorded_playback")),
        record=dict(as_of=row["as_of"], origin=row["origin"], version=row["version"], mode=v["mode"]),
        steps=steps,
        delivery=delivery,
        recap=v["recap"],
        changes=v["changes"],
        report=subset(v, "body event risks missing next_checks sources"),
        visible_sources=[record_for(state, k)["accession"] for k in row["prefix"]] + [row["accession"]],
    )
