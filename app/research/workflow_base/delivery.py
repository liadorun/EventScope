"""Project public statements independently of the coordinator's opinion."""

from .sources import category, project
from .records import items, rows, strings, text, index


def statement(w, item, *fields):
    """Publish only attributed, user-facing fields, with verified paragraph locations."""
    out = {k: text(item.get(k)) for k in fields if text(item.get(k))}
    out["sources"] = w.archive.locate(item.get("sources"))
    return out


def author_fields(w, document):
    """The same published fields apply to a report and to a separate author addendum."""
    return dict(
        author_category=text(document.get("category")),
        basis=[
            statement(w, i, "claim", "assumption", "kind")
            for i in rows(document.get("basis"), "claim")
        ],
        hypotheses=[
            statement(w, i, "text", "basis", "test", "assumption")
            for i in rows(document.get("hypotheses"))
        ],
        **{
            field: strings(document.get(field))
            for field in ("unverified", "risks", "missing", "next_checks")
        },
    )


def positions(w, review):
    records, unmatched, notes = {}, [], []
    for q in review.get("questions", []):
        key = q["issue"]
        records[key] = dict(
            statement(w, q, "claim", "reason", "text"), issue=key, responses=[], response=None
        )
    for message in w.replies:
        supplement = author_fields(w, message["supplement"])
        if message["note"] or any(supplement.values()):
            notes.append(
                dict(
                    note=message["note"],
                    sources=w.archive.locate(message.get("sources")),
                    event=message["event"],
                    **supplement,
                )
            )
        for a in message["responses"]:
            answer = statement(w, a, "position", "reason", "text")
            key = index(a.get("issue"))
            if key in records:
                records[key]["responses"].append(answer)
                records[key]["response"] = answer
            else:
                unmatched.append(answer)
                w.archive.problems.append(dict(unknown_response=a.get("issue")))
    differences, unresolved = {}, []
    decision = w.coordination.get("differences")
    for entry in items(decision):
        item = entry if isinstance(entry, dict) else dict(issue=entry)
        key = index(item.get("issue"))
        impact = text(item.get("impact"))
        if key in records:
            differences[key] = dict(records[key], open=True, impact=impact)
        else:
            w.archive.problems.append(dict(unknown_difference=entry))
            unresolved.append(impact or text(entry))
    incomplete = decision is None or unresolved or unmatched
    # An empty coordinator list cannot close an unanswered issue. Other workflows
    # may accept free prose, so the structured reply contract is opt-in.
    def needs_reply(q):
        if not w.cfg.get("review_intake"):
            return False
        replies = q["responses"]
        return len(replies) != 1 or not (replies[0].get("position") and replies[0].get("reason"))

    unknown = [q for i, q in records.items() if i not in differences and (incomplete or needs_reply(q))]
    return dict(
        exchanges=list(records.values()),
        differences=list(differences.values()),
        unclassified=unknown,
        author_notes=notes,
        unmatched_responses=unmatched,
        unmatched_differences=unresolved,
    )


def source_note(refs):
    def label(r):
        return r["id"] + (" §" + str(r["index"]) if r["index"] is not None else " 报价")

    return "（" + "、".join(map(label, refs)) + "）" if refs else "（未定位原文）"


def describe(item, *fields):
    return " ".join(item[k] for k in fields if item.get(k)) + source_note(item["sources"])


def author_lines(fields):
    for item in fields["basis"]:
        if item.get("claim"):
            yield (
                "作者说明　"
                + describe(item, "kind", "claim")
                + ("　假设为" + item["assumption"] if item.get("assumption") else "")
            )
    for item in fields["hypotheses"]:
        if item.get("text"):
            yield "研究假设　" + describe(item, "text", "basis", "assumption", "test")
    for line in fields["unverified"]:
        yield "待核线索　" + line


TERM_LABELS = dict(
    phase="交易阶段",
    closed_at="实际完成日期",
    offer_usd="每股现金对价",
    regulator="监管进度",
    vote="股东表决",
    latest_date="预计完成期限",
    updates="本次条款更新",
)


def held_labels(keys):
    return "、".join(TERM_LABELS.get(k, k) for k in sorted(keys))


def tracking_lines(details):
    for item in details.get("item_updates", []):
        yield f"原记录（{item['origin']}）　{item['original']}" + source_note(
            item["original_sources"]
        )
        update = "　".join(filter(None, (item["note"], item.get("text"))))
        yield "跟踪员本期意见　" + update + source_note(item["sources"])
        if item["close"]:
            yield "跟踪员决定停止追踪此项。"
    count = details.get("unlinked_count")
    if count:
        yield f"另有 {count} 条研究记录尚未关联，原跟踪项保留。"
        for record in details["unlinked_notes"]:
            if record["note"]:
                yield "待关联意见　" + describe(record, "note")


def render(body, recap, d):
    lines = [body]
    if d["report_sources"]:
        lines.append("本稿引用" + source_note(d["report_sources"]))
    if recap:
        lines.append("本期复盘　" + recap["summary"] + source_note(recap["sources"]))
    lines.extend(author_lines(d))
    if d["held_fields"]:
        lines.append("尚待核对　" + held_labels(d["held_fields"]))
        for key, hold in d["field_holds"].items():
            if "proposed" in hold:
                lines.append(
                    f"数据员待核提议（{hold['document']}）　{TERM_LABELS.get(key, key)}　{hold['proposed']}"
                    + source_note(hold["sources"])
                )
    if d.get("category_note"):
        lines.append(d["category_note"])
    if d["review_reason"]:
        lines.append("核查说明　" + d["review_reason"])
    if d["caveat"]:
        lines.append("核查提醒　" + d["caveat"])
    if d["note"]:
        lines.append("Master 协调意见　" + d["note"])
    differences = {r["issue"]: r for r in d["differences"]}
    unknown = {r["issue"] for r in d["unclassified"]}
    for issue in d["exchanges"]:
        key = issue["issue"]
        item = differences.get(key)
        label = (
            "Master 标出的不同意见"
            if item
            else ("尚未归纳的核查意见" if key in unknown else "核查与回应")
        )
        lines.append(f"{label} {key}　" + describe(issue, "claim", "reason", "text"))
        for answer in issue["responses"]:
            lines.append("投研员　" + describe(answer, "position", "reason", "text"))
        if not issue["responses"]:
            lines.append("未找到对应此项的作者回应。")
        if item and item["impact"]:
            lines.append("Master 认为可能的影响　" + item["impact"])
    for answer in d["unmatched_responses"]:
        lines.append("尚未关联的投研员回应　" + describe(answer, "position", "reason", "text"))
    for comment in d["unmatched_differences"]:
        lines.append("尚未关联的协调意见　" + (comment or "编号待核实"))
    for i in d["author_notes"]:
        lines.append("投研员补充（单独保留）　" + describe(i, "note"))
        lines.extend(author_lines(i))
        for key, label in (
            ("risks", "补充风险"),
            ("missing", "补充缺口"),
            ("next_checks", "补充待查"),
        ):
            if i[key]:
                lines.append(label + "　" + "、".join(i[key]))
    for supplement in d["supplemental_reviews"]:
        lines.append("补充核查　" + describe(supplement, "summary", "reason", "caveat"))
    if d["status"] == "unreviewed":
        lines.append("独立核查未完成。")
    if d["revised"]:
        lines.append("核查针对初稿，最新修订尚未经完整复审。")
    if d["gaps"]:
        lines.append("本期有未完成的工作，详见研究记录。")
    return "\n\n".join(lines)


def deliver(w, *, projection=None, public_category=None):
    draft = w.draft
    cited = w.archive.locate
    review = w.reviews[0] if w.reviews else {}
    discussion = positions(w, review)
    status = (
        "partial"
        if not draft
        else "unreviewed"
        if not review
        else "disputed"
        if discussion["differences"]
        else "unclassified"
        if discussion["unclassified"] or any(
            g["reason"] in ("unconfirmed_intake", "unresolved_receipt") for g in w.gaps)
        else "updated"
        if w.replies
        else "delivered"
    )
    details = dict(
        **discussion,
        status=status,
        as_of=w.req["as_of"],
        revised=len(w.drafts) > 1,
        gaps=w.gaps,
        **author_fields(w, draft),
        report_sources=cited(draft.get("sources")),
        submitted_sources=cited(w.drafts[0].get("sources")) if w.drafts else [],
        note=text(w.coordination.get("note")),
        review_reason=text(review.get("reason")),
        checks=[
            statement(w, i, "claim", "reason", "text") for i in rows(review.get("checks"), "claim")
        ],
        supplemental_reviews=[
            statement(w, i, "summary", "reason", "caveat") for i in w.supplemental_reviews
        ],
        caveat=text(review.get("caveat")),
    )
    # Receipt verification is independent of the author's response and unresolved disputes.
    if review and getattr(w, "review_evidence", None):
        details["review_evidence"] = w.review_evidence
        # Keep the quoted words separate from the verified evidence collection.
        # Invalid quotations retain a pointer for inspection but add no evidence.
        details["checks"] = [
            dict(row, sources=cited([row["paragraph"]]) if row["verdict"] == "matched" else [])
            for row in w.review_checks
        ]
    # Sourced terms and the presence of an authored opinion are independent.
    facts = projection if projection is not None else project(w.old, w.reading, w.archive)
    details["held_fields"] = facts.pop("held_fields")
    details["field_holds"] = facts["field_holds"]
    evidence = facts["evidence"]
    seen = {(r["id"], r["index"]) for r in evidence}

    def collect(field, refs):
        for ev in w.archive.evidence(field, refs):
            loc = ev["id"], ev["index"]
            if loc not in seen:
                evidence.append(ev)
                seen.add(loc)

    for held in details["field_holds"].values():
        collect("proposal", held.get("sources", []))
    collect("research", details["report_sources"])
    collect("submitted", details["submitted_sources"])
    for group in (
        "basis",
        "exchanges",
        "checks",
        "unmatched_responses",
        "supplemental_reviews",
        "author_notes",
    ):
        for item in details[group]:
            collect(group, item["sources"])
            if group == "author_notes":
                for detail in item["basis"] + item["hypotheses"]:
                    collect("supplement", detail["sources"])
            for answer in item.get("responses", []):
                collect("response", answer["sources"])
    for item in (
        rows(w.tracking.get("updates"))
        + rows(w.tracking.get("watch"))
        + rows(draft.get("hypotheses"))
        + w.observations()
    ):
        collect("observation", cited(item.get("sources")))
    raw = w.tracking.get("recap")
    recap = (
        raw if isinstance(raw, dict) else dict(summary=text(raw), sources=w.tracking.get("sources"))
    )
    recap = statement(w, recap, "summary") if text(recap.get("summary")) else None
    if recap:
        collect("recap", recap["sources"])
    body = text(
        draft.get("summary")
    ) or "本期尚未形成研究稿。以下为数据员解读，未经整稿核查。" + text(w.reading.get("event"))
    classification = public_category or (
        category(draft, facts) if any(e["id"] == w.doc["id"] for e in evidence) else "pending"
    )
    proposed = details["author_category"]
    if public_category is None and proposed and proposed.casefold() != classification:
        details["category_note"] = f"投研员原分类为 {proposed}，公共接口显示为 {classification}。"
    return dict(
        **facts,
        category=classification,
        summary=render(body, recap, details),
        risks=details["risks"],
        missing=details["missing"],
        next_checks=details["next_checks"],
        method_checks=[],
        event_description=text(w.reading.get("event")),
        case_memory=w.case,
        delivery=details,
        recap=recap,
    )
