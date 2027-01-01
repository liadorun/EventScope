"""Six roles. Coordination is bounded, and publication needs no approval token."""

from copy import deepcopy

from common.bridge import digest
from .records import revise, rows, strings, text, token


def assignments(plan):
    tasks = {}
    for row in rows(plan.get("tasks")):
        who, task = token(row.get("role")), text(row.get("task"))
        if who and task:
            tasks[who] = "\n".join(filter(None, (tasks.get(who), task)))
    return tasks


def read(w, task, reserve, **extra):
    result = w.ask("data", "inspect", task, reserve, **extra)
    if result:
        previous = w.reading
        w.reading = {**previous, **result}
        if isinstance(result.get("updates"), dict) and isinstance(previous.get("updates"), dict):
            w.reading["updates"] = {**previous["updates"], **result["updates"]}
        w.events[-1]["facts"] = w.research_facts()
        return True
    return False


def track(w, task, reserve, **extra):
    result = w.ask(
        "tracking",
        "reflect",
        task,
        reserve,
        reading=w.reading,
        case=w.case,
        requested=w.doc["id"] in w.cfg["recap_ids"],
        **extra,
    )
    if result:
        prior = w.tracking
        w.tracking = revise(w, prior, result, "watch", "Q")
        if prior.get("updates"):
            w.tracking["updates"] = rows(prior["updates"]) + rows(result.get("updates"))
        return True
    return False


def author(w, task, reserve, **extra):
    result = w.ask(
        "research",
        "revise" if w.draft else "draft",
        task,
        reserve,
        reading=w.reading,
        **w.author_inputs(),
        case=w.case,
        tracking=w.tracking,
        **extra,
    )
    # The author chooses whether to publish an edit. An unwrapped response remains
    # visible to readers, including a legacy summary with citations and category.
    revising = bool(w.draft)
    report = result.get("report", {} if revising else result)
    if not isinstance(report, dict):
        w.gap("research", "invalid_report")
        report = {}
    if revising and result:
        w.replies.append(
            dict(
                event=len(w.events),
                note="\n".join(strings([result.get("note"), result.get("summary")])),
                sources=result.get("sources"),
                supplement={
                    k: v
                    for k, v in result.items()
                    if k not in ("report", "summary", "responses", "note", "sources")
                },
                responses=rows(result.get("responses", report.get("responses")), "reason"),
            )
        )
        if not report:
            return False
    patch = {k: v for k, v in report.items() if k not in ("note", "responses")}
    if revising and "summary" in patch and not text(patch["summary"]):
        w.gap("research", "invalid_body")
        return False
    if not patch or (not revising and not text(patch.get("summary"))):
        w.gap("research", "missing_body")
        return False
    w.draft = revise(w, w.draft, patch, "hypotheses", "H")
    w.drafts.append(deepcopy(w.draft))
    return True


def submission(w):
    return dict(report=w.draft, recap=w.tracking.get("recap"), **w.review_inputs())


def inspect(w, task):
    packet = submission(w)
    review = w.ask(
        "review", "inspect", task, 0, draft=packet, reading=w.reading, focus=w.cfg["review_focus"]
    )
    if not review or not any(
        review.get(k) for k in ("reason", "checks", "questions", "issues", "caveat")
    ):
        w.gap("review", "missing_opinion")
        return []
    questions = rows(review.get("questions"), "reason")
    for issue in rows(review.get("issues"), "reason"):
        if issue not in questions:
            questions.append(issue)
    questions = [dict(q, issue=i) for i, q in enumerate(questions, 1)]
    w.reviews.append(dict(review, questions=questions, draft=digest(packet)))
    w.submissions.append(deepcopy(packet))
    return questions


def coordinate(w, final=False):
    packet = dict(
        submitted=w.submissions[0],
        latest=submission(w),
        review=w.reviews[0],
        replies=w.replies,
        supplemental_reviews=w.supplemental_reviews,
        previous_coordination=w.coordination,
        final=final,
    )
    return w.ask(
        "master",
        "coordinate",
        "归纳双方实际意见、已核实处与仍存差异。",
        0,
        coordination=packet,
        reading=w.reading,
        case=w.case,
        tracking=w.tracking,
    )


def follow_up(w, tasks):
    """Only promote complementary work once the author has integrated it."""
    saved = w.reading, w.tracking, w.case
    pending_count = len(w.unlinked_items)
    request = dict(
        review=w.reviews[0], draft=w.draft, replies=deepcopy(w.replies), coordination=w.coordination
    )
    for role, task in tasks.items():
        if role == "data":
            read(w, task, 1, prior_reading=w.reading, **request)
        elif role == "tracking":
            track(w, task, 1, prior_tracking=w.tracking, **request)
        elif role == "case":
            w.case = w.read_book(task, 1) or w.case
        elif role == "review":
            request["supplemental_review"] = w.ask(
                "review", "advice", task, 1, mode="advice", question=task, **request
            )
            if request["supplemental_review"]:
                w.supplemental_reviews.append(request["supplemental_review"])
    previous_replies = len(w.replies)
    if not author(w, tasks.get("research", "整合补查和回应，独立更新完整报告。"), 0, **request):
        w.reading, w.tracking, w.case = saved
        del w.unlinked_items[pending_count:]
        w.gap("follow_up", "not_integrated")
        if w.remaining() and len(w.replies) > previous_replies:
            w.coordination = coordinate(w, final=True) or w.coordination
        return
    # The first coordination note referred to an earlier draft. Never reuse its verdict.
    final = coordinate(w, final=True) if w.remaining() else {}
    if not final:
        w.gap("coordinate", "no_final_note")
    w.coordination = final


def investigate(w):
    if not w.open_filing():
        w.gap("read", "no_passages")
        return
    plan = w.ask("master", "decide", "根据本期原文和前情规划研究并分工。", 6)
    tasks = assignments(plan)
    read(w, tasks.get("data", "还原本期事实、条件和例外。"), 5)
    past = w.old.get("memory", {}).get("history", [])
    reuse = next(
        (e.get("case_memory") for e in past if e["document"] == plan.get("reuse_case")), None
    )
    order = [r for r in dict.fromkeys([*tasks, "case", "tracking"]) if r in ("tracking", "case")]
    cost = dict(tracking=1, case=0 if reuse else 2)
    for i, role in enumerate(order):
        reserve = 2 + sum(cost[r] for r in order[i + 1 :])
        if role == "tracking":
            track(w, tasks.get(role, "对照历史判断，更新问题和复盘。"), reserve)
        elif reuse:
            w.case = deepcopy(reuse)
            w.record("case", "reuse", w.case, dict(document=plan["reuse_case"]))
        else:
            w.case = w.read_book(tasks.get(role, "从本地案例库寻找可用问题和不适用条件。"), reserve)
    if not author(w, tasks.get("research", "结合原文独立研究，交付完整报告。"), 1):
        return
    questions = inspect(w, tasks.get("review", "独立核对送审稿、复盘与公告原文。"))
    if not questions:
        return
    w.round += 1
    author(
        w,
        "逐项回应，可同意、修订或保留不同意见。",
        int(w.remaining() > 1),
        prior_draft=w.draft,
        feedback=questions,
    )
    w.round += 1
    w.coordination = coordinate(w)
    extra = assignments(w.coordination)
    if extra and w.remaining():
        follow_up(w, extra)
    elif extra:
        w.gap("follow_up", "budget")
