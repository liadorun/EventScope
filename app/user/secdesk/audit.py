"""Private investor view of an existing team_workflow report. Never call the model to fill a gap."""

import re

from archive_view.view import sanitize_text
from user.presentation import JOBS, ROLES

_TITLE = dict(JOBS, select="选读材料", advice="交付补充意见", request="提出协作请求",
              extract="提取研究字段", intake="登记审稿待办")
# Project only shared outputs, never the raw submission, prompts or retrieved book passages.
_PUBLIC = set("""
    content text body summary answer event reason note caveat task tasks role query open_ids
    action question questions issues issue claim replies responses response checks position
    label status result differences observations recap changes risks missing next_checks
    hypotheses watch updates ack tags sources index paragraph quote as_of advice document
    reuse_case basis assumption test original original_sources report review_reason unverified
    revised unclassified state open closed close title job value sequence statement rationale
    name current prior proposed evidence target recommendation change follow_up before after
    verified ref kind created_at type disposition author reviewer resolution detail impact notice
""".split())
_PRIVATE = re.compile(
    r'<(?:think|thinking|reasoning)\b[^>]*>.*?(?:</(?:think|thinking|reasoning)\s*>|\Z)'
    r'|\b(?:sk-[\w-]{10,}|bearer\s+[^\s,，。]+)'
    r'|(?:api[_ -]?key|密码|密钥|password|authorization)\s*[:=：]\s*[^\s,，。]+',
    re.IGNORECASE | re.DOTALL,
)


def _obj(v):
    return v if isinstance(v, dict) else {}


def _rows(v):
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _safe(v):
    if isinstance(v, (list, tuple)):
        return [_safe(x) for x in v]
    if isinstance(v, dict):
        return {key: _safe(value) for key, value in v.items() if key in _PUBLIC}
    if isinstance(v, str):
        return sanitize_text(_PRIVATE.sub("[已隐藏]", v))
    return v if type(v) in (int, float, bool) else None


def _select(row, fields):
    return {k: _safe(row[k]) for k in fields.split() if k in row}


def _step(event, dates):
    role, job = str(event.get("role", "")), str(event.get("job", ""))
    inputs = _obj(event.get("inputs"))
    output = event.get("output")
    title = _TITLE.get(job, "协作记录")
    if job == "inspect":
        title = "核对原文与送审稿" if role == "review" else "解读本期公告"
    step = dict(role=ROLES.get(role, "研究团队"), job=_safe(job), title=title,
                **_select(event, "status round source"), **_select(inputs, "attempts paragraphs"))
    if job != "intake" and isinstance(inputs.get("task"), str):
        step["task"] = _safe(inputs["task"])
    if isinstance(inputs.get("history"), dict):
        h = inputs["history"]
        included = h.get("included")
        if isinstance(included, list):
            step["past"] = [dates.get(str(key), "前期") for key in included]
        if isinstance(h.get("omitted"), list):
            step["omitted"] = len(h["omitted"])
    if job == "retrieve":
        # The receipt records titles and page identifiers. Do not include any page text.
        hits = _obj(output).get("hits")
        step["books"] = [_select(row, "title chapter book match_page pages complete") for row in _rows(hits)]
        skipped = _obj(output).get("omitted")
        step["skipped"] = len(skipped) if isinstance(skipped, list) else 0
        step["query"] = _safe(inputs.get("query"))
    elif job == "commit":
        step["result"] = _select(_obj(output), "sequence")
    else:
        step["result"] = _safe(output)
    return step


def audit(frame):
    """Read only a single saved edition, including the exact memory inherited at that time."""
    f = _obj(frame)
    report = _obj(f.get("report"))
    team = _obj(_obj(report.get("orchestration")).get("team"))
    usage = _obj(report.get("usage"))
    state = _obj(report.get("memory"))
    history = _rows(state.get("history"))
    current = _obj(_obj(report.get("research")).get("event"))
    dates = {str(row["document"]): _safe(str(row.get("as_of", "")))[:10] for row in history if row.get("document")}
    last = next((item for item in reversed(history) if item.get("document") == f.get("trigger_id")), {})
    steps = [_step(row, dates) for row in _rows(team.get("events"))]
    # No inference about open items from prose. A free-text update is distinct from an
    # explicitly linked change, and a private branch never replaces the primary report.
    memory = dict(
        sequence=_safe(state.get("sequence")), dates=list(dates.values()), saved=bool(last),
        note=_safe(last.get("tracking_note")),
        **_select(current, "opened updates unlinked"),
        **_select(state, "queue active"),
    )
    delivery = _obj(report.get("delivery"))
    return dict(
        private=bool(f.get("follow_up")), steps=steps, memory=memory,
        usage=_select(usage, "calls tokens cached"),
        gaps=[_select(item, "step job reason role") for item in _rows(delivery.get("gaps"))],
        review=_select(delivery, "status revised review_reason exchanges differences unclassified "
                                 "unmatched_responses unmatched_differences unverified note caveat author_notes"),
        recap=_safe(report.get("recap")),
    )
