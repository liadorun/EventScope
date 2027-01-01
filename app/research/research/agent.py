"""Case-guided public research. A caller supplies bounded I/O, never a data directory."""
from copy import deepcopy
import re
from common.bridge import digest, require, validate_report
from ..client import ModelError
from ..evidence import BLANK, EvidenceTools
from ..model import assemble, compact, decode, search, read_indices, FIELDS
from .methods import load_card, instructions
from .prompts import SYSTEM, PROMPTS, messages
from .scenarios import calculate

VERSION = "backend-research-0.4"
# Always index core terms alongside the model's searches. Keep these separate in trace.
INDEX = ["entered into", "in cash", "approved the adoption", "stockholders approved", "shareholders approved",
         "consummated", "merger agreement was terminated", "second request"]
MAX_BYTES = 13300


def configuration(settings):
    return dict(version=VERSION, client=settings.public(), prompts=digest([SYSTEM, PROMPTS]),
                search_index=INDEX, top_per_method=5, read_bytes=MAX_BYTES, read_limit=10)


def history_key(req):
    old = req["previous"]
    return digest(dict(visible=req["visible"], policy=req["policy"], trigger=req["trigger_id"],
                       as_of=req["as_of"], previous=None if not old else
                       {k: old[k] for k in ("terms", "evidence", "category", "method_checks", "summary", "memory") if k in old}))


def valid_query(text,limit=60):
    """All routes use the same grammar for literal, local passage searches."""
    return bool(isinstance(text,str) and 0<len(text)<=limit
                and re.fullmatch(r"[a-zA-Z0-9$% ,.'&()/\-]+",text) and re.search(r"[a-zA-Z0-9]",text))


def lookup(tools, doc, plans, methods):
    groups = ["core", *methods]
    require(set(plans) == set(groups), "计划必须包含 core 和全部方法编号")
    for key in groups:
        qs = plans[key]
        require(isinstance(qs, list) and 1 <= len(qs) <= 8 and all(valid_query(q) for q in qs),
                "各组检索词应是简短英文短语列表")
    ranked, snippets = {}, {}
    for key, qs in [("index", INDEX)] + [(k, plans[k]) for k in groups]:
        result = search(tools, doc["id"], qs)
        tools.trace[-1]["method"] = key
        hits = result["hits"][:5]
        ranked[key] = [x["index"] for x in hits]
        for hit in hits:
            snippets.setdefault(str(hit["index"]), hit["snippet"])
    return dict(by_group=ranked, snippets=snippets)


def open_selected(tools, doc, action):
    chosen = read_indices(action, doc, None)
    opened = {}
    for i in chosen[:10]:
        text = tools.passage(doc["id"], i)
        # Trim long source paragraphs visibly. No quoting outside the returned text.
        part = text[:1800]
        payload = {**opened, i: part}
        if len(compact(payload).encode()) > MAX_BYTES:
            tools.trace[-1].update(returned_chars=0, reason="byte_limit")
            continue
        tools.trace[-1].update(returned_chars=len(part), truncated=len(text) > len(part), result_sha256=digest(part))
        opened[i] = part
    require(opened, "没有读到正文，请选择有效段号")
    return opened


def field_evidence(action, opened):
    updates, evidence = {}, []
    entries = action.get("updates")
    require(isinstance(entries, dict) and set(entries) <= FIELDS, "updates 只接受有新证据的规定字段")
    for field, item in entries.items():
        require(isinstance(item, dict), "每个变更字段需给 value 和 index")
        value, i = item.get("value"), item.get("index")
        require(type(i) is int and i in opened and isinstance(value, (str, int, float))
                and str(value).lower() not in ("", "unknown", "pending"), "值须明确，index 必须在已读范围内")
        line = opened[i]
        if field in ("phase", "regulator", "vote"):
            require(isinstance(value, str), "状态请用指定英文枚举")
        if field == "phase":
            require(not re.search(r"\b(if|unless|might|could|proposed to|intends? to|plans? to)\b.{0,65}"
                                  r"(?:enter|sign|complet|terminat|consummat|clos)", line, re.I),
                    "条件假设无法证明交易阶段")
        if field == "offer_usd":
            require(not re.search(r"in cash (?:or|plus|and)\b|at (?:the )?holder.s election|"
                                  r"exercise price|each (?:stock )?option|cash and stock", line, re.I),
                    "选择支付、混合支付和期权条款不能确认为固定现金对价")
        updates[field] = value
        evidence.append(dict(field=field, index=i, quote=line))
    return updates, evidence


def checked_text(value, limit=400):
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit, "判断、缺口和复核条件均须简明填写")
    return value.strip()


def interpret(req, pack, plan, opened, action):
    updates, evidence = field_evidence(action, opened)
    checks = action.get("checks")
    rules = instructions(pack)
    require(isinstance(checks, dict) and set(checks) == set(rules), "四项方法都要单独核查")
    audit, cited = [], set()
    for row in pack["lineage"]:
        key = row["id"]
        item = checks[key]
        require(isinstance(item, dict), "每项核查需用对象")
        refs = item.get("refs")
        require(isinstance(refs, list) and len(refs) <= 3 and
                all(type(i) is int and i in opened for i in refs), "方法核查只能引用本轮已读段落")
        refs = list(dict.fromkeys(refs))
        cited.update(refs)
        finding = checked_text(item.get("finding")) if refs else "本期已读材料中没有可引用的新增依据。"
        audit.append(dict(**row, method=rules[key], queries=plan[key], finding=finding,
                          gap=checked_text(item.get("gap")), revisit=checked_text(item.get("revisit")),
                          refs=[dict(id=req["trigger_id"], index=i) for i in refs]))
    for i in sorted(cited - {e["index"] for e in evidence}):
        evidence.append(dict(field="context", index=i, quote=opened[i]))
    require(evidence, "至少引用一个有效段落，无法判断时引用上下文并写 pending")
    result = assemble(req, dict(action, updates=updates, evidence=evidence), opened)
    prose = "\n".join([result["summary"], *result["risks"], *result["next_checks"],
                       *(x[k] for x in audit for k in ("finding", "gap", "revisit"))])
    require(not re.search(r"(?:建议|应该|立即|请)(?:加仓|买入|卖出|做空|抄底)|"
                          r"(?:成交概率|成功概率|失败概率|收益率|价差率|年化回报)[为约是达\s:：]*\d", prose),
            "请删除交易指令、概率和回报估算")
    terms = result["terms"]
    if not terms["price_usd"]:
        require(not re.search(r"(?:现价|股价|市价|当前报价|潜在价差|每股损失|情景损失)"
                              r"(?:约为|为|约|是|达|[:：]|预计|\s)*[$￥]?\s*\d", prose),
                "缺同股报价，不能填写市价、价差或损失")
    if terms["vote"] != "approved":
        require(not re.search(r"股东(?:大会|会|投票|表决)?(?:已经|已|一致|正式)+通过", prose),
                "缺正式股东通过证据")
    if terms["regulator"] != "cleared":
        require(not re.search(r"(?:监管|反垄断)(?:机构|部门|审查|审批)?(?:已经|已|全部|正式)+(?:批准|通过|放行)", prose),
                "缺监管放行证据")
    result["method_checks"] = audit
    return result


def quote_update(req):
    doc, old = req["visible"][-1], req["previous"]
    before = old["terms"] if old else BLANK
    terms = dict(before, price_usd=doc["price"])
    evidence = [e for e in old["evidence"] if e["field"] != "price_usd"] if old else []
    evidence.append(dict(field="price_usd", id=doc["id"], index=None, quote=doc["price"]))
    return dict(terms=terms, category=old["category"] if old else "pending",
                changes=[dict(key="price_usd", before=before["price_usd"], after=doc["price"])]
                if before["price_usd"] != doc["price"] else [], evidence=evidence,
                summary="本次只有同股报价。未收到新的交易条件或审批披露。",
                risks=old["risks"] if old else [], next_checks=old["next_checks"] if old else ["查交易公告"],
                missing=[k for k, v in terms.items() if v in (None, "unknown") and k != "closed_at"],
                method_checks=deepcopy(old["method_checks"]) if old else [])


class Analyst:
    def __init__(self, channel, *, reference_id=None, coverage=True, reconcile=True, pack=None):
        self.channel = channel
        self.reference_id = reference_id
        self.pack = load_card() if pack is None else pack
        self.config = configuration(channel.settings)
        self.coverage = coverage
        self.reconcile = reconcile
        if reconcile:
            self.config["reconciliation"] = "evidence-only-v1"
        if coverage:
            from .coverage import TOPICS
            self.config.update(version="backend-research-0.4.1", coverage=TOPICS)

    def check_live_scope(self, req):
        from .data import check_scope
        check_scope(req)

    def __call__(self, request):
        return self.process(request,self.research)

    def process(self,request,filing_job, *, quote_job=quote_update, include_scenario=True):
        """Shared accounting boundary. A quote cannot execute the filing callback."""
        req = deepcopy(request)
        tools = EvidenceTools(req)
        doc, old = req["visible"][-1], req["previous"]
        card = self.pack["card"]
        config_hash = digest(self.config)
        if old:
            meta = old.get("meta", {})
            require(meta.get("card_sha256") == digest(card) and meta.get("config_sha256") == config_hash
                    and meta.get("policy_sha256") == digest(req["policy"])
                    and meta.get("reference_id") == self.reference_id and "method_checks" in old,
                    "不能复用其他方法、配置或策略的历史")
        log = []
        key = digest(dict(request=history_key(req), card=digest(card), config=config_hash,
                          reference_id=self.reference_id))
        mode = "offline_rules"
        try:
            if doc["kind"] == "quote":
                data = quote_job(req)
                tools.trace.append(dict(tool="quote", id=doc["id"], price=doc["price"]))
            else:
                if getattr(self.channel, "live", False):
                    self.check_live_scope(req)
                require(filing_job is not None, "报价通道不能处理公告")
                data = filing_job(req, doc, tools, log, key)
            if include_scenario:
                scenario = calculate(req, data["terms"], self.reference_id if doc["kind"] == "quote" else None)
                tools.trace.append(dict(tool="scenario", result=scenario))
                data.update(scenario=scenario, gross_spread_pct=scenario["gross_spread_pct"])
        except (ModelError, ValueError) as exc:
            data = dict(category="failed", summary="本期分析未通过，保留上次有效状态。",
                        terms=deepcopy(old["terms"] if old else BLANK), evidence=[], changes=[],
                        method_checks=[], risks=[], next_checks=["人工核对失败原因"], missing=[], error=str(exc))
        if doc["kind"] == "filing":
            mode = self.channel.mode(log)
        new = [x for x in log if not x["cached"] and mode == "live_model"]
        usage = dict(calls=len(new), tokens=sum(x["tokens"] for x in new)
                     if all(x.get("tokens") is not None for x in new) else None,
                     cached=sum(x["cached"] for x in log), attempts=log if mode != 'offline_rules' else [])
        if data.get("audit_note") and mode != "fixture":
            mode = "offline_rules"
        return validate_report(req, dict(schema="report.v1", trigger_id=doc["id"], mode=mode,
            **data, trace=tools.trace, usage=usage,
            meta=dict(model=self.channel.settings.model, run_id=digest([key, log])[:20], config_sha256=config_hash,
                      card_sha256=digest(card), card_id=card["id"], learning_origin=self.pack["origin"],
                      reference_id=self.reference_id, policy_sha256=digest(req["policy"]), visible_sha256=digest(req["visible"]),
                      request_sha256=key, status="offline_reconciliation" if data.get("audit_note") else "development_preview")))

    def research(self, req, doc, tools, log, key):
        payload, feedback = {}, ""
        for stage in ("plan", "read", "report"):
            while True:
                msg = messages(req, self.pack, stage, payload, feedback)
                reply = self.channel.turn(doc["id"], key, stage, msg, log)
                action = None
                try:
                    action = decode(reply)
                    if stage == "plan":
                        payload = lookup(tools, doc, action, instructions(self.pack))
                        plan = action
                    elif stage == "read":
                        if self.coverage:
                            from .coverage import supplement
                            opened = supplement(tools, doc, read_indices(action, doc, None))
                        else:
                            opened = open_selected(tools, doc, action)
                        payload = dict(read=opened, searches=plan)
                    else:
                        return interpret(req, self.pack, plan, opened, action)
                    feedback = ""
                    break
                except ValueError as exc:
                    feedback = str(exc)
                    log[-1]["rejected"] = feedback
                    if self.reconcile and stage == "report" and action and any(
                            x["stage"] == "report" and x.get("rejected") == feedback for x in log[:-1]):
                        from .recover import local_fallback
                        try:
                            return local_fallback(req, self.pack, plan, opened, action, tools)
                        except ValueError:
                            pass
                    require(len(log) < 4 and not any(x.get("rejected") for x in log[:-1]), feedback)
                    if self.reconcile and stage == "report":
                        feedback += "。若缺少明示的预计交割日请删除 latest_date。会议日期不能作为交割日期。签约和现金额各需对应段号。"

