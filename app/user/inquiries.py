"""Owner-only research linked to one published edition.

An explicit user question travels to the same research team via the private
question path. It is never appended to an SEC paragraph, the shared brief,
a public research frame, an evaluation example or a future filing.
"""

from copy import deepcopy

from common.bridge import digest, timestamp
from .research import public_report
from .storage import RequestError, ensure, uid


def by_parent(state):
    """Index previously saved answers without changing any edition or its publication date."""
    records = state["records"]
    grouped = {}
    for rid, child in records.items():
        if child.get("origin") != "question":
            continue
        parent = records.get(child.get("parent_id"))
        if parent and all(child[k] == parent[k] for k in ("event_id", "accession", "as_of", "prefix")):
            grouped.setdefault(parent["report_id"], {})[rid] = child
    return grouped


def missing_draft(frame):
    """An execution can return useful notes but no manuscript after a model timeout."""
    report = frame["report"]
    manuscript = report.get("event_research") or {}
    body = manuscript.get("body")
    return ((report.get("delivery") or {}).get("status") == "partial"
            or not isinstance(body, str) or not body.strip())


PARTIAL_NOTICE = "补查尚未形成完整正文，已保留本次工作记录。请检查服务或额度后重试。"


def results(state, row, *, include_body=True, grouped=None):
    """Join explicit tasks and direct questions by answer ID, never by question wording."""
    parent = row["report_id"]
    children = (by_parent(state) if grouped is None else grouped).get(parent, {})
    items = [dict(deepcopy(task), parent_id=parent) for task in row.get("inquiries", [])]
    linked = {item.get("report_id") for item in items}
    for item in items:
        # Keep incomplete attempts in research history without listing each
        # attempt as a new direct question under the same edition.
        linked.update(item.pop("previous_attempts", []))
    # Older direct questions only have a child-to-parent link. Supplements from a
    # different set of attachments share parent_id but are not question answers.
    for rid, child in children.items():
        if rid not in linked:
            items.append(dict(inquiry_id=rid, parent_id=parent, report_id=rid, origin="direct",
                              text=child["question"], status="saved", watch_ids=[]))
    for item in items:
        rid = item.get("report_id")
        if rid and rid not in children:
            item.pop("report_id")
            item.update(status="unavailable", message="无法核对这份补查与原报告的对应关系。")
        elif rid:
            frame = children[rid]["frame"]
            # This also recovers incomplete answers saved by earlier releases.
            if missing_draft(frame):
                item["status"] = "pending"
                item.setdefault("message", PARTIAL_NOTICE)
            else:
                item["status"] = "saved"
                if include_body:
                    item["answer"] = public_report(frame)["body"]
    # An older disclosure changes the visible prefix. Expose a request for the
    # new edition, never an answer from the old one or an implicit paid rerun.
    # Compute it at read time so stopped watches and stale tabs cannot trigger it.
    if row["origin"] in ("backfill", "revised_context"):
        event = state["events"][row["event_id"]]
        if parent in event["main"] and event["tracking"]:
            covered = {wid for task in items for wid in task.get("watch_ids", [])}
            for q in eligible(event, row):
                wid = q["watch_id"]
                if wid not in covered:
                    items.append(dict(inquiry_id=digest([parent, wid]), parent_id=parent,
                                      text=q["text"], watch_ids=[wid], origin="watch",
                                      status="awaiting_confirmation",
                                      message="本期材料已调整，尚未用调整后的材料补查。请确认后再发起。"))
    return items


def edition_info(state, row):
    """Old report links only. Never merge old conclusions into a new answer or its model context."""
    event = state["events"][row["event_id"]]
    parent = row["parent_id"] if row["origin"] == "question" else row["report_id"]
    records = state["records"]
    if parent not in event["main"]:
        if any(records[rid]["accession"] == row["accession"] and records[rid]["origin"] == "revised_context"
               for rid in event["main"]):
            return dict(historical_edition=True)
        return {}
    if row["origin"] != "revised_context":
        return {}
    earlier = []
    for old in records.values():
        if old["report_id"] == parent:
            break
        if (old["event_id"] == row["event_id"] and old["accession"] == row["accession"]
                and old["origin"] != "question" and timestamp(old["as_of"]) <= timestamp(row["as_of"])):
            earlier.append(dict(report_id=old["report_id"], materials_count=len(old["prefix"]) + 1))
    return dict(previous_editions=earlier[::-1]) if earlier else {}


def _attempt(flow, row, item):
    try:
        response = flow.question(row["report_id"], item["text"])
    except RequestError as exc:
        # No fallback to the main authorisation, no automatic retry or rollback of the report.
        item.update(status="pending", message=str(exc))
        return
    if item.get("report_id"):
        item.setdefault("previous_attempts", []).append(item["report_id"])
    item["report_id"] = response["record"]["report_id"]
    if missing_draft(flow.s["records"][item["report_id"]]["frame"]):
        item.update(status="pending", message=PARTIAL_NOTICE)
    else:
        item["status"] = "saved"
        item.pop("message", None)


def address(flow, row, text, *, watch_ids=None):
    tasks = row.setdefault("inquiries", [])
    if any(item["text"] == text for item in tasks):
        return
    item = dict(inquiry_id=uid(), text=text, watch_ids=watch_ids or [],
                origin="watch" if watch_ids else "initial", status="pending")
    tasks.append(item)
    _attempt(flow, row, item)


def eligible(event, row):
    # Never apply a question registered later to an earlier disclosure.
    return [q for q in event.get("watch_questions", {}).values()
            if timestamp(q["created_at"]) < timestamp(row["as_of"])]


def on_update(flow, event, row):
    # Only genuinely new releases run under the original approval.
    questions = eligible(event, row)
    if not questions:
        return
    brief = "\n".join(q["text"] for q in questions)
    address(flow, row, brief, watch_ids=[q["watch_id"] for q in questions])


def retry(flow, row, inquiry_id):
    view = next((i for i in results(flow.s, row, include_body=False)
                 if i["inquiry_id"] == inquiry_id), None)
    ensure(view and view["status"] != "unavailable", "请从原报告中选择要重试的个人问题。")
    if view["status"] == "saved":
        return  # A repeated click must not make a second paid request.
    tasks = row.setdefault("inquiries", [])
    item = next((i for i in tasks if i["inquiry_id"] == inquiry_id), None)
    if item is None:
        # First explicit recheck on a rebuilt report, or retry of a direct question.
        item = dict(view)
        item.pop("parent_id")
        tasks.append(item)
    _attempt(flow, row, item)
