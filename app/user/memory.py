"""Confirmed personal changes, isolated by the caller's user and timeline.

Private notes and preferences never become research input. A separate event
subscription can request an owner-only inquiry on a later disclosure.
"""

from copy import deepcopy
import hashlib
import json
from uuid import uuid4


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请提供完整内容和对应的记录标识。")
    return value


def _bucket(scope, session_id, event_id):
    if scope == "profile":
        return "profile"
    if scope == "session":
        return "session:" + _text(session_id)
    if scope == "event":
        return "event:" + _text(event_id)
    raise ValueError("请选择个人、本次会话或当前事件。")


def _preference(memory, change, session_id, as_of):
    scope = change.get("scope", "profile")
    key = _bucket(scope, session_id, change.get("event_id"))
    groups = memory.get("preferences", {})
    group = groups.get(key, {})
    before = group.get("items", [])
    op = change.get("op", "add")
    item_id = None
    if op == "add":
        text = _text(change.get("text"))
        for row in before:
            if row["text"] == text:
                return dict(changed=False, item_id=row["item_id"], scope=scope)
        item_id = uuid4().hex
        after = before + [dict(item_id=item_id, text=text, created_at=as_of)]
    elif op == "remove":
        item_id = _text(change.get("item_id"))
        after = [x for x in before if x["item_id"] != item_id]
    elif op == "clear":
        after = []
    elif op == "undo":
        after = group.get("undo", before)
    else:
        raise ValueError("请选择新增、移除、清空或撤回。")
    if after != before:
        # One reversible edit per scope. Retries never roll back the next edit.
        updated = dict(items=after)
        if op != "undo":
            updated["undo"] = before
        memory["preferences"] = {**groups, key: updated}
    return dict(changed=after != before, item_id=item_id, scope=scope)


def private_only(state):
    """Keep old personal notes. Retire legacy sharing state and outstanding confirmations once."""
    if state.get("personal_version") == 2:
        return
    memory = state.get("memory", {})
    for f in memory.get("feedback", {}).values():
        for k in ("summary", "shared_at", "withdrawn_at"):
            f.pop(k, None)
        f["status"] = "private"
    memory["requests"] = {
        k: v
        for k, v in memory.get("requests", {}).items()
        if v["receipt"].get("status") in (None, "private")
    }
    state["proposals"] = {}
    state["personal_version"] = 2


def _feedback(memory, change, as_of):
    records = memory.get("feedback", {})
    if change.get("kind") not in ("fact", "quality", "other"):
        raise ValueError("请指定反馈类型。")
    fields = {k: _text(change.get(k)) for k in ("event_id", "report_id", "kind", "text")}
    evidence = change.get("evidence", "")
    if not isinstance(evidence, str):
        raise ValueError("请用文字说明核对依据。")
    fields["evidence"] = evidence
    for existing in records.values():
        if all(existing[k] == v for k, v in fields.items()):
            return dict(changed=False, feedback_id=existing["feedback_id"], status=existing["status"])
    key = uuid4().hex
    row = dict(fields, feedback_id=key, created_at=as_of, status="private")
    memory["feedback"] = {**records, key: row}
    return dict(changed=True, feedback_id=key, status=row["status"])


def apply(state, change, *, session_id, as_of):
    """Commit a user-approved change. An optional request_id protects delayed retries."""
    if change.get("action") not in ("preference", "feedback"):
        raise ValueError("未知的个人记忆操作。")
    memory = state.get("memory", {}).copy()
    token = change.get("request_id")
    if token is not None:
        token = _text(token)
        fingerprint = hashlib.sha256(
            json.dumps([session_id, change], sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        prior = memory.get("requests", {}).get(token)
        if prior:
            if prior["fingerprint"] != fingerprint:
                raise ValueError("请求已使用，请重新预览并确认。")
            result = dict(prior["receipt"], changed=False, replayed=True)
            if "feedback_id" in result:
                result["status"] = memory["feedback"][result["feedback_id"]]["status"]
            return result
    action = change.get("action")
    if action == "preference":
        result = _preference(memory, change, session_id, as_of)
    else:
        result = _feedback(memory, change, as_of)
    if token is not None:
        memory["requests"] = {
            **memory.get("requests", {}),
            token: dict(fingerprint=fingerprint, receipt=result.copy()),
        }
    if result["changed"] or token is not None:
        state["memory"] = memory
    return result


def view(state, *, session_id, event_id=None):
    """A detached personal view, never a model prompt or 实验评测 payload."""
    memory = state.get("memory", {})
    groups = memory.get("preferences", {})
    result = {}
    for scope in ("profile", "session", "event"):
        if scope == "event" and event_id is None:
            result[scope] = []
        else:
            key = _bucket(scope, session_id, event_id)
            result[scope] = groups.get(key, {}).get("items", [])
    result["feedback"] = [
        f for f in memory.get("feedback", {}).values() if event_id is None or f["event_id"] == event_id
    ]
    return deepcopy(result)


def watches(event):
    """Only explicit questions go to the private research branch. Never use preferences as tasks."""
    return deepcopy(list(event.get("watch_questions", {}).values()))


def watch_request(state, req):
    """Return exactly the event and wording the investor is consenting to."""
    from .storage import required, ensure

    key = required(req, "event_id")
    event = state["events"].get(key)
    ensure(event is not None, "请选择已有的研究事件。")
    op = req.get("op", "add")
    ensure(op in ("add", "remove"), "请选择添加或停止关注这个问题。")
    request = dict(action="watch_question", op=op, event_id=key)
    if op == "remove":
        wid = required(req, "watch_id")
        item = event.get("watch_questions", {}).get(wid)
        ensure(item, "当前事件没有这个关注问题，请刷新后再选。")
        request.update(watch_id=wid, text=item["text"])
    else:
        request["text"] = required(req, "text")
    return request


def change_watch(event, req, now):
    """Store a reversible subscription without changing the report or its public timeline."""
    group = event.setdefault("watch_questions", {})
    if req["op"] == "remove":
        wid = req["watch_id"]
        changed = group.pop(wid, None) is not None
    else:
        wid = next((k for k, q in group.items() if q["text"] == req["text"]), None)
        changed = wid is None
        if changed:
            wid = uuid4().hex
            group[wid] = dict(watch_id=wid, text=req["text"], created_at=now)
    return dict(screen="saved", event_id=event["event_id"], changed=changed, watch_id=wid,
                items=watches(event), status="private")
