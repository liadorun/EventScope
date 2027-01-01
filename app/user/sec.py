"""数据集 sec_tools.v1 boundary. No network client or event classifier lives here.

Inject filing_tools.sec_tools.call_tool when it is available. FixtureTools supports
only the synthetic catalogue shipped with the contract and no external I/O.
"""

from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from common.bridge import digest, read, require, timestamp
from .bundle import read_filing

_PACKAGE = Path(__file__).resolve().parents[1] / "sec_tool_examples"
TOOL_DEFINITIONS = read(_PACKAGE / "六项工具定义.json")
_PARAMS = {t["function"]["name"]: t["function"]["parameters"] for t in TOOL_DEFINITIONS}
FIXTURE_CONTEXT = dict(
    mode="fixture", as_of="2025-04-30T23:59:59-04:00", catalog="synthetic-A", contract="sec_tools.v1"
)
_ET = ZoneInfo("America/New_York")


def _time(value):
    require(isinstance(value, str), "请提供带时区的资料时点")
    return timestamp(value)


def _day(as_of):
    return _time(as_of).astimezone(_ET).date()


def date_range(period, as_of):
    """Return inclusive US Eastern filing dates, independent of machine locale."""
    today = _day(as_of)
    if period == "previous_month":
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1).isoformat(), end.isoformat()
    days = {"today": 1, "last_3_days": 3, "last_7_days": 7, "last_30_days": 30}
    require(period in days, "请选择明确的查询日期")
    return (today - timedelta(days=days[period] - 1)).isoformat(), today.isoformat()


def _check(value, rule):
    # The 数据集 menu uses only these three parameter types.
    if rule["type"] == "array":
        require(isinstance(value, list) and value, "请使用非空列表")
        for item in value:
            _check(item, rule["items"])
        require(len(set(value)) == len(value), "查询条件有重复")
    elif rule["type"] == "integer":
        require(type(value) is int and rule["minimum"] <= value <= rule["maximum"], "页长超出检索范围")
    else:
        require(isinstance(value, str) and value.strip(), "请补充查询条件")
        if "pattern" in rule:
            require(re.fullmatch(rule["pattern"], value), "日期、公司或申报号格式有误")


def _file_scope(document_id, accession):
    # IDs may be opaque. If 数据集 scopes them to a filing, check the scope
    # independently of the optional accession field.
    scoped = re.match(r"^(\d{10}-\d{2}-\d{6})/", document_id)
    require(not scoped or scoped[1] == accession, "文件标识与公告申报号不符")


def _arguments(name, args, as_of):
    require(name in _PARAMS and isinstance(args, dict), "未知公告工具或参数")
    schema = _PARAMS[name]
    require(
        set(schema["required"]) <= args.keys() <= schema["properties"].keys(), "公告工具参数缺失或超出约定"
    )
    for key, value in args.items():
        _check(value, schema["properties"][key])
    if name == "get_filing":
        for key in args.get("document_ids", []):
            _file_scope(key, args["accession"])
    if "start_date" in args:
        require(
            date.fromisoformat(args["start_date"]) <= date.fromisoformat(args["end_date"]) <= _day(as_of),
            "查询日期超过可见范围",
        )
    if name == "trace_history" and "since" in args:
        require(date.fromisoformat(args["since"]) <= _day(as_of), "历史起点超过可见范围")
    if name == "check_updates":
        require(("since" in args) != ("checkpoint" in args), "首次同步与续查起点需二选一")
        if "since" in args:
            require(_time(args["since"]) <= _time(as_of), "同步起点超过可见范围")


def _matches(row, args):
    if "ciks" in args and not set(args["ciks"]).intersection(row["ciks"]):
        return False
    if "forms" in args and row["form"] not in args["forms"]:
        return False
    return "start_date" not in args or args["start_date"] <= row["filing_date"] <= args["end_date"]


def _check_result(name, args, ctx, result, seed):
    require(
        result["mode"] == ctx["mode"]
        and result["contract"] == ctx["contract"]
        and result.get("catalog", ctx["catalog"]) == ctx["catalog"]
        and _time(result["as_of"]) == _time(ctx["as_of"]),
        "资料来源、版本或时点不一致",
    )
    require(result["status"] in {"ok", "error", "partial", "empty", "ambiguous"}, "无法确定公告查询状态")
    through = result["coverage"].get("through")
    if through:
        limit = _day(ctx["as_of"]) if len(through) == 10 else _time(ctx["as_of"])
        require(
            (date.fromisoformat(through) if len(through) == 10 else _time(through)) <= limit,
            "覆盖日期超过可见范围",
        )
    data = result["data"]
    rows = data.get("items", [])
    if name == "get_filing" and "filing" in data:
        row = data["filing"]
        require(row["accession"] == args["accession"], "原件申报号与请求不符")
        if row.get("version_available_at"):
            require(
                _time(row["version_available_at"]) <= _time(row["available_at"]), "该版原件晚于研究时点"
            )
        docs = {d["document_id"]: d for d in data["documents"]}
        contents = data.get("contents", [])
        require(len(docs) == len(data["documents"]), "原件清单存在重复版本")
        require(len({p["document_id"] for p in contents}) == len(contents), "正文重复")
        for part in [*data["documents"], *contents]:
            require(part.get("accession", row["accession"]) == row["accession"], "附件与公告申报号不符")
            _file_scope(part["document_id"], row["accession"])
            for attr in ("available_at", "version_available_at"):
                if part.get(attr):
                    require(_time(part[attr]) <= _time(row["available_at"]), "文件版本晚于该期公告")
        for body in contents:
            require(body["document_id"] in docs, "内容没有对应的原件")
            doc = docs[body["document_id"]]
            for field in ("filename", "url"):
                require(field not in body or body[field] == doc.get(field), "正文来源与原件清单不一致")
            if "document_ids" in args:
                require(body["document_id"] in args["document_ids"], "返回了未选择的附件")
        rows = [*rows, row]
    for row in rows:
        if name == "resolve_company":
            require(re.fullmatch(r"[0-9]{10}", row["cik"]), "公司识别码无效")
            if "available_at" not in row:
                continue
        when = _time(row["available_at"])
        require(when <= _time(ctx["as_of"]), "发现尚未公开的材料")
        if name == "resolve_company":
            continue
        require(
            date.fromisoformat(row["filing_date"]) <= _day(ctx["as_of"]) and _matches(row, args),
            "结果超出指定的主体、表单或申报日期",
        )
        if name == "trace_history":
            start = (
                date.fromisoformat(args["since"])
                if "since" in args
                else _day(seed["available_at"]) - timedelta(days=365)
            )
            require(
                row["accession"] != args["seed_accession"]
                and when < _time(seed["available_at"])
                and date.fromisoformat(row["filing_date"]) >= start,
                "回溯结果超出起点或历史范围",
            )
        elif name == "check_updates":
            changed = _time(row["change_at"]) if row.get("change_at") else when
            require(when <= changed <= _time(ctx["as_of"]), "更正时间超出可见范围")
            if "since" in args:
                require(changed > _time(args["since"]), "同步结果早于或等于起点")


class SecGateway:
    """The host supplies the material split independently of 数据集 and model-supplied arguments."""

    def __init__(self, call_tool, *, split="dev"):
        self._tool = call_tool
        self.split = split

    def call(self, name, arguments, *, context):
        try:
            ctx = {k: context[k] for k in ("contract", "mode", "catalog", "as_of")}
            require(
                ctx["contract"] == "sec_tools.v1" and ctx["mode"] and ctx["catalog"],
                "请确认 数据集 工具版本和资料来源",
            )
            _time(ctx["as_of"])
            _arguments(name, arguments, ctx["as_of"])
            seed = None
            if name == "trace_history":
                # A trace may be initiated after a restart. Re-establish the
                # seed's own publication cutoff without relying on client data.
                source = self.call("get_filing", {"accession": arguments["seed_accession"]}, context=ctx)
                if source["status"] == "error":
                    return source
                seed = source["data"]["filing"]
            result = deepcopy(self._tool(name, deepcopy(arguments), context=dict(ctx)))
            _check_result(name, arguments, ctx, result, seed)
            return result
        except (TypeError, KeyError, AttributeError) as exc:
            raise ValueError("公告服务的上下文或返回结构不完整") from exc

    def document(self, accession, *, context, document_ids=None, include_primary=None, selector=None):
        """Return one 研究后端 filing, keeping the per-file positions of every readable passage.

        Explicit selection takes precedence over the optional selector. By
        default the former reads only selected files and the latter augments
        the primary. Only the application supplies the selector and context.
        """

        def fetch(ids=None):
            args = {"accession": accession}
            if ids is not None:
                args["document_ids"] = ids
            return self.call("get_filing", args, context=context)

        if document_ids is not None:
            _check(document_ids, _PARAMS["get_filing"]["properties"]["document_ids"])
        require(include_primary is None or type(include_primary) is bool, "主文选项需要是布尔值")
        return read_filing(fetch, document_ids, include_primary, selector, split=self.split)


class FixtureTools:
    """Read-only 数据集 dialogue replay plus local filtering of its synthetic rows.

    Recorded successes take precedence. To exercise the two recorded failures
    explicitly, instantiate with fault='16-partial' or fault='17-retry'.
    Unrecorded searches use literal text only. No new document is invented.
    """

    def __init__(self, *, fault=None):
        cases = read(_PACKAGE / "离线对话样例.json")["cases"]
        self._cases = sorted(cases, key=lambda c: c["id"] != fault)
        self._companies, self._filings, self._bodies = {}, {}, {}
        self._basis, self._synonyms, self._checkpoints = {}, {}, {}
        self._through = max((c["context"]["as_of"] for c in cases), key=_time)
        for case in cases:
            result = case["result"]
            if result["status"] in {"error", "partial"}:
                continue
            name, args = case["call"]["name"], case["call"]["arguments"]
            data = result["data"]
            if name == "resolve_company":
                self._companies.update((x["cik"], x) for x in data["items"])
            elif name == "get_filing":
                acc = args["accession"]
                self._filings[acc] = data["filing"]
                self._bodies[acc] = data["documents"]
                self._bodies.update((x["document_id"], x) for x in data["contents"])
            elif name == "trace_history":
                for row in data["items"]:
                    self._basis[args["seed_accession"], row["accession"]] = row["basis"]
            elif name == "search_candidates":
                self._synonyms[args["event_hint"]] = args.get("terms", [])
            elif name == "check_updates":
                self._checkpoints[result["next_checkpoint"]] = (args["ciks"], result["as_of"])
                for item in data["items"]:
                    self._filings.setdefault(
                        item["accession"], {k: v for k, v in item.items() if k != "change"}
                    )

    def __call__(self, name, arguments, *, context):
        require(
            context["mode"] == "fixture" and context["catalog"] == FIXTURE_CONTEXT["catalog"],
            "虚构目录仅供离线联调",
        )
        for case in self._cases:
            if case["context"] == context and case["call"] == {"name": name, "arguments": arguments}:
                return deepcopy(case["result"])
        as_of = context["as_of"]
        through = min(as_of, self._through, key=_time)
        result = dict(
            contract=context["contract"],
            mode="fixture",
            as_of=as_of,
            status="ok",
            data={},
            coverage=dict(scope="fixture", through=through, gaps=[]),
            next_cursor=None,
            next_checkpoint=None,
            warnings=["范围仅含虚构目录。"],
            error=None,
        )
        if through != as_of:
            result["coverage"]["gaps"].append("after_fixture")
            result["status"] = "partial"
        visible = {acc: r for acc, r in self._filings.items() if _time(r["available_at"]) <= _time(as_of)}
        args = arguments
        if name == "get_filing":
            acc = args["accession"]
            if acc not in visible or acc not in self._bodies:
                msg = "当前范围内无可用记录" if acc not in visible else "目录中有记录，样例未提供正文"
                return dict(
                    result, status="error", error=dict(code="NOT_AVAILABLE", retryable=False, message=msg)
                )
            docs = self._bodies[acc]
            ids = {d["document_id"] for d in docs}
            wanted = args.get(
                "document_ids",
                [d["document_id"] for d in docs if d["filename"] == visible[acc]["primary_document"]],
            )
            missing = [k for k in wanted if k not in ids or k not in self._bodies]
            if missing:
                result["warnings"].append("部分文件未收录。")
                result["status"] = "partial"
            data = dict(
                filing=visible[acc],
                documents=docs,
                missing_documents=missing,
                contents=[self._bodies[k] for k in wanted if k not in missing],
            )
            return deepcopy(dict(result, data=data))

        rows = [row for row in visible.values() if _matches(row, args)]
        rows.sort(key=lambda r: _time(r["available_at"]), reverse=True)
        if name == "resolve_company":
            query = args["query"].casefold()
            rows = [
                c
                for c in self._companies.values()
                if any(query in str(c[k]).casefold() for k in ("cik", "ticker", "name"))
                and ("exchange" not in args or c["exchange"] == args["exchange"])
            ]
            if len(rows) > 1:
                result["status"] = "ambiguous"
        elif name == "search_candidates":
            hint = args["event_hint"]
            terms = [hint] + args.get("terms", [])
            for topic, expansion in self._synonyms.items():
                if hint in topic or topic in hint:
                    terms.extend(expansion)
            result["warnings"].append("离线样例仅按已收录的词语和条目检索。")
            hits, skipped = [], 0
            for row in rows:
                docs = self._bodies.get(row["accession"], [])
                matches = []
                if not docs:
                    skipped += 1
                for doc in docs:
                    key = doc["document_id"]
                    for i, line in enumerate(self._bodies.get(key, {}).get("passages", [])):
                        term = next((t for t in terms if t.casefold() in line.casefold()), None)
                        if term:
                            matches.append(
                                dict(field="body", term=term, document_id=key, index=i, excerpt=line[:160])
                            )
                if matches or set(row["item_codes"]) & set(args.get("item_codes", [])):
                    hits.append(dict(row, matches=matches))
            result["coverage"].update(
                indexed=len(rows), text_checked=len(rows) - skipped, files_skipped=skipped
            )
            if skipped:
                result["status"] = "partial"
                result["coverage"]["gaps"].append("body_index")
            rows = hits
        elif name == "trace_history":
            seed = visible.get(args["seed_accession"])
            require(seed, "回溯起点在当前时点不可用")
            start = args.get("since", (_day(seed["available_at"]) - timedelta(days=365)).isoformat())
            ciks = set(seed["ciks"] + args.get("related_ciks", []))
            rows = [
                dict(row, basis=self._basis.get((seed["accession"], row["accession"]), ["same_cik"]))
                for row in rows
                if _time(row["available_at"]) < _time(seed["available_at"])
                and row["filing_date"] >= start
                and ciks.intersection(row["ciks"])
            ]
        elif name == "check_updates":
            since = args.get("since")
            if "checkpoint" in args:
                token = args["checkpoint"]
                if token in self._checkpoints:
                    ciks, since = self._checkpoints[token]
                    require(ciks == args["ciks"], "请使用相同主体的检查点")
                else:
                    scope, _, since = token.partition("@")
                    require(scope == digest(args["ciks"]), "检查点与主体不符")
            require(_time(since) <= _time(as_of), "检查点超过当前时点")
            rows = [
                dict(r, change="new") for r in reversed(rows) if _time(r["available_at"]) > _time(since)
            ]
            if result["status"] == "ok":
                # Same directory, subjects and high-water mark mean the same snapshot,
                # even if the first window overlaps the seed or contains multiple pages.
                result["next_checkpoint"] = next(
                    (
                        token
                        for token, identity in self._checkpoints.items()
                        if identity == (args["ciks"], as_of)
                    ),
                    digest(args["ciks"]) + "@" + as_of,
                )

        scope = digest([name, context, {k: v for k, v in args.items() if k != "cursor"}])
        start = 0
        if "cursor" in args:
            # A replayed first page may have a named cursor defined by 数据集.
            page = next(
                (
                    c
                    for c in self._cases
                    if c["context"] == context
                    and c["result"]["next_cursor"] == args["cursor"]
                    and c["call"]["name"] == name
                ),
                None,
            )
            if page:
                raise ValueError("请使用原分页筛选条件")
            prefix, _, offset = args["cursor"].partition("@")
            require(prefix == scope and offset.isdigit(), "分页条件或时点发生变化")
            start = int(offset)
        stop = start + args.get("page_size", 25)
        if stop < len(rows):
            result.update(next_cursor=scope + "@" + str(stop), next_checkpoint=None)
        if not rows and result["status"] == "ok":
            result["status"] = "empty"
        return deepcopy(dict(result, data={"items": rows[start:stop]}))
