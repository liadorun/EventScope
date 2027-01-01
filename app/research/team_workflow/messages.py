"""Flexible replies. Normalize communication, leave substantive interpretation to the author."""

import json
import re
from decimal import Decimal, DecimalException
from operator import add, sub, mul, truediv

from ..model import decode as decode_object
from ..workflow_base.records import normalize, text, token
from ..workflow_base.workspace import share
from .receipt import json_block


def decode(raw):
    try:
        return decode_object(raw)
    except ValueError:
        # A report may be ordinary prose, a JSON string, or another JSON value.
        try:
            value = json.loads(raw)
        except ValueError:
            return {"content": raw}
        return {"content": value if isinstance(value, str) else raw}


class _Object(dict):
    """Keep the original fields until assignment boundaries have been checked."""

    def __init__(self, pairs):
        self.fields = [(token(k), v) for k, v in pairs]
        super().__init__(self.fields)


def _assignments(row):
    """Expand only unambiguous task sequences. Never guess a missing assignee."""
    if not isinstance(row, _Object):
        raise ValueError("任务必须逐项列出")
    if len(row.fields) == len(row) and "role2" not in row:
        # Normal objects can contain fields in either order.
        tasks = [dict(row)]
    else:
        tasks = []
        who = None
        waiting = False
        for key, value in row.fields:
            if key in ("role", "role2"):
                if key == "role2" and who and token(value) == token(who):
                    continue  # redundant label on one task
                if waiting or (key == "role2" and not tasks):
                    raise ValueError("同一任务包含多个岗位")
                who, waiting = value, True
            elif key == "task" and who is not None:
                # Repeated task fields after one named role belong to that role.
                tasks.append(dict(role=who, task=value))
                waiting = False
            else:
                raise ValueError("不能确定任务与岗位的对应关系")
        if waiting or not tasks:
            raise ValueError("岗位缺少任务")
    for task in tasks:
        role = token(task.get("role"))
        if role not in ("data", "case", "tracking", "research", "review") or not text(task.get("task")):
            raise ValueError("无效岗位或空任务")
        task["role"] = role
    return tasks


def dispatch(raw, info, *, require_review):
    """Decode initial dispatch before json.loads can drop duplicate assignment fields."""
    source = raw.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(\{.*?\})\s*```", source, re.I | re.S)
    if fence:
        source = fence[1]
    if not source.startswith(("{", "[")):
        block = json_block(source) if "```" in source else None
        if block is None:
            if not source or source.lower().startswith("```json"):
                raise ValueError("分工表未完成")
            return decode(raw)  # prose plans remain supported
        source = block
    result = json.loads(source, object_pairs_hook=_Object)
    if not isinstance(result, _Object) or not result or len(result.fields) != len(result):
        raise ValueError("分工表顶层字段异常")
    declared = result.get("tasks")
    if "tasks" not in result:
        content = text(result.get("content"))
        block = json_block(content) if "```" in content else None
        if block or content.startswith("{"):
            nested = json.loads(block or content, object_pairs_hook=_Object)
            if isinstance(nested, _Object) and "tasks" in nested:
                if len(nested.fields) != len(nested):
                    raise ValueError("嵌套分工表字段重复")
                result["tasks"] = declared = nested["tasks"]
        if "tasks" not in result:
            if {"role", "task"}.intersection(result):
                raise ValueError("未在 tasks 列表中提交分工")
            return dict(result)
    if not isinstance(declared, list):
        raise ValueError("分工表必须是列表")
    tasks = [task for item in declared for task in _assignments(item)]
    if require_review and tasks and not any(t["role"] == "review" for t in tasks):
        raise ValueError("分工缺少审稿任务")
    if any(len(row.fields) != len(row) or "role2" in row for row in declared):
        info["dispatch_repaired"] = True
    return dict(result, tasks=tasks)


def prose(item):
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return ""
    return next(
        (
            text(item.get(k))
            for k in ("content", "body", "summary", "text", "answer")
            if text(item.get(k))
        ),
        "",
    )


def authored(data, revision):
    nested = data.get("report")
    body = prose(nested) or prose(data)
    if not body and not revision and not data.get("action"):
        body = text(data.get("note"))
    fields = {
        k: v
        for k, v in data.items()
        if k
        not in (
            "report",
            "content",
            "body",
            "summary",
            "text",
            "answer",
            "note",
            "responses",
            "action",
        )
    }
    if isinstance(nested, dict):
        fields.update(nested)
    # Preserve an unconventional structured manuscript, including a wrapped revision.
    if not body and not data.get("action"):
        material = {
            k: v for k, v in data.items() if k not in ("sources", "responses", "action", "note")
        }
        if not revision and material and nested != {}:
            body = json.dumps(material, ensure_ascii=False, indent=2)
        elif revision and not isinstance(nested, dict) and material:
            data = dict(
                data,
                note="\n".join(
                    filter(
                        None,
                        (
                            text(data.get("note")),
                            json.dumps(material, ensure_ascii=False, indent=2),
                        ),
                    )
                ),
            )
    if body:
        fields["summary"] = body
        # A replacement body does not inherit the previous version's citations.
        fields.setdefault("sources", [])
    if not revision:
        return fields
    reply = {k: v for k, v in data.items() if k in ("responses", "note", "sources")}
    if body or isinstance(nested, dict):
        reply["report"] = fields
    else:
        reply.update(fields)
    return reply


def interpret(role, job, raw, problems, actions):
    data = share(normalize(raw, problems))
    if not data or role == "extract":
        return data
    body = prose(data)
    if token(data.get("action")) in actions:
        # If a writer hands in a manuscript with a tool request, retain the manuscript.
        if role != "research" or not (body or prose(data.get("report"))):
            return data
        problems.append(dict(deferred_action=data.pop("action")))
    if job == "advice":
        if body:
            data["summary"] = body
    elif role == "research":
        return authored(data, job == "revise")
    elif role == "data":
        if body:
            data["event"] = body
        elif not text(data.get("event")):
            # Keep an unfamiliar disclosure shape available to the reader and next period.
            details = {
                k: v for k, v in data.items() if k not in ("sources", "observations", "tags")
            }
            if details:
                data["event"] = json.dumps(details, ensure_ascii=False, indent=2)
    elif role == "tracking" and body:
        data["summary"] = body
        if not data.get("recap"):
            data["recap"] = dict(summary=body, sources=data.get("sources"))
    elif role == "master" and body:
        data.setdefault("note" if job == "coordinate" else "reason", body)
    elif role == "review" and body:
        data.setdefault("reason", body)
    elif role == "search" and body:
        data.setdefault("query", body)
    elif role == "case" and body:
        data["summary"] = body
    return data


def arithmetic(request):
    operations = dict(add=add, subtract=sub, multiply=mul, divide=truediv)
    try:
        left, right = [Decimal(str(request[k])) for k in ("a", "b")]
        if not (left.is_finite() and right.is_finite()):
            raise ValueError
        result = operations[token(request.get("op"))](left, right)
        if result.is_finite():
            return dict(result=str(result))
    except (KeyError, ValueError, DecimalException):
        pass
    return dict(notice="无法按给定输入验算，请检查运算、数值和除数。")
