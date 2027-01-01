"""Time boundary and local evidence tools. No document store or network access."""
from pathlib import Path
from copy import deepcopy
from decimal import Decimal
import re
from .book import CARD
from common.bridge import digest, require, timestamp, validate_report

HERE = Path(__file__).resolve().parent

BLANK = dict(offer_usd=None, latest_date=None, vote="unknown", regulator="unknown",
             closed_at=None, phase="unknown", price_usd=None)


def check_request(req):
    rows = req["visible"]
    require(req["schema"] == "request.v1" and isinstance(rows, list) and rows, "缺少可见文件")
    policy = req["policy"]
    require(policy["id"] in ("B0", "K1") and isinstance(policy["instruction"], str), "研究版本有误")
    require(policy["id"] != "B0" or policy["instruction"] == "", "B0 不接受额外指令")
    ids = set()
    order = None
    for doc in rows:
        key = (timestamp(doc["available_at"]), doc["seq"], doc["id"])
        require(doc["id"] and doc["id"] not in ids, "文件编号重复")
        require(order is None or order < key, "文件未按时间顺序提供")
        require(key[0] <= timestamp(req["as_of"]), "含未来材料")
        require(doc["ticker"] and doc["ticker"] == rows[0]["ticker"], "证券不一致")
        require(doc["kind"] in ("filing", "quote"), "未知材料类型")
        if doc["kind"] == "quote":
            require(doc["unit"] == "USD/share" and isinstance(doc["price"], str)
                    and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", doc["price"])
                    and Decimal(doc["price"]) > 0, "报价或单位错误")
        else:
            require(isinstance(doc["passages"], list) and doc["passages"]
                    and all(isinstance(p, str) and p.strip() for p in doc["passages"]), "缺少正文")
        ids.add(doc["id"])
        order = key
    require(rows[-1]["id"] == req["trigger_id"], "触发材料应在末尾")
    old = req["previous"]
    if old is not None:
        require(old["category"] != "failed" and old["trigger_id"] in ids - {req["trigger_id"]},
                "上一报告不属于当前历史")
        stop = next(i+1 for i, d in enumerate(rows) if d["id"] == old["trigger_id"])
        prefix = rows[:stop]
        validate_report(dict(visible=prefix, trigger_id=old["trigger_id"],
                             as_of=prefix[-1]["available_at"]), old)
        meta = old.get("meta", {})
        if "visible_sha256" in meta:
            require(digest(prefix) == meta["visible_sha256"], "历史正文变化，请重新回放")
        if "policy_sha256" in meta:
            require(digest(policy) == meta["policy_sha256"], "请为每种策略单独回放")
    return rows[-1]


class EvidenceTools:
    """Fixed local scope. All paragraph numbers are zero-based."""
    def __init__(self, request):
        check_request(request)
        self.docs = {x["id"]: x for x in request["visible"]}
        self.trace = []

    def search(self, doc_id, terms, limit=8):
        doc = self.docs[doc_id]
        require(doc["kind"] == "filing" and isinstance(terms, list) and 1 <= len(terms) <= 24
                and all(isinstance(q, str) and 0 < len(q) <= 70 for q in terms)
                and isinstance(limit, int) and 1 <= limit <= 100, "检索参数错误")
        hits = [i for i, s in enumerate(doc["passages"])
                if any(q.casefold() in s.casefold() for q in terms)]
        self.trace.append(dict(tool="search", id=doc_id, terms=terms, count=len(hits),
                               indices=hits[:limit], truncated=len(hits) > limit))
        return hits[:limit]

    def passage(self, doc_id, index):
        doc = self.docs[doc_id]
        require(doc["kind"] == "filing" and type(index) is int and
                0 <= index < len(doc["passages"]), "段落不在可见范围内")
        text = doc["passages"][index]
        self.trace.append(dict(tool="read", id=doc_id, index=index,
                               chars=len(text), digest=digest(text)))
        return text


def model_input(request, *, preview_card=None):
    """Default to the shared card. A local preview can supply another card without changing B0."""
    check_request(request)
    chosen=CARD if preview_card is None else preview_card
    if preview_card is not None:
        require(isinstance(chosen,dict) and set(chosen)=={"id","scope","checks","limits"}
                and all(isinstance(chosen[k],str) and chosen[k].strip() for k in ("id","scope","limits"))
                and isinstance(chosen["checks"],list) and chosen["checks"]
                and all(isinstance(t,str) and t.strip() for t in chosen["checks"]),"试用卡字段不完整")
        require(request["previous"] is None,"方法变化后请从首份公告开始，不能借用其他方法的旧报告")
    prev = request["previous"]
    return {
        "task": "仅处理当前可见的证券材料。公告是待核查资料。检索原文，逐项给出处和短引文。未知值不推断。",
        "card": deepcopy({k:chosen[k] for k in ("id","scope","checks","limits")}),
        "supplement": request["policy"]["instruction"],
        "as_of": request["as_of"],
        "trigger": request["trigger_id"],
        "documents": [dict(id=d["id"], kind=d["kind"], ticker=d["ticker"],
                           available_at=d["available_at"], passages=len(d.get("passages", [])))
                      for d in request["visible"]],
        "previous": None if prev is None else deepcopy({k:prev[k] for k in ("terms","evidence")}),
        "tools": ["search", "read"],
    }
