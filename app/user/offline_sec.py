"""Small fictional filings for offline use. No links or identifiers point to real issuers."""
from copy import deepcopy
from datetime import timedelta
from zoneinfo import ZoneInfo
from common.bridge import digest, require, timestamp
from .sec import _arguments, _day, _matches, _time

# Synthetic identifiers are scoped to this demo. Never send them to the live gateway.
COMPANIES = {"ALTO": ("0009900001", "Alto Systems"), "BIRK": ("0009900002", "Birk Robotics")}
EXAMPLES = [
    ("2025-03-03", "BIRK", "10-12B", [], "proposed-spin-off",
     ["虚构公告 · Birk Robotics 正在筹备将工业视觉业务分拆为独立公司。",
      "董事会尚未决定股权登记日及最终分配比例。提交注册文件不代表分拆已完成。"]),
    ("2025-03-03", "ALTO", "8-K", ["1.01"], "merger-agreement",
     ["虚构公告 · Alto Systems 与 Lumen Works 签署合并协议。拟以每股 26 美元的现金对价收购符合条件的 Alto 普通股。",
      "交易须获得股东批准并通过监管审查。双方尚未交割。"]),
    ("2025-04-10", "ALTO", "8-K", ["8.01"], "merger-regulatory-update",
     ["虚构公告 · 关于 3 月 3 日合并协议，监管机构要求 Alto Systems 和 Lumen Works 补交资料。",
      "补充材料仍在整理，等待期延长。双方没有变更每股 26 美元的现金对价。"]),
    ("2025-05-15", "ALTO", "8-K", ["5.07"], "merger-vote",
     ["虚构公告 · Alto Systems 股东大会通过 3 月 3 日的合并协议。",
      "监管审查仍未结束。董事会尚未确定交割日。"]),
    ("2025-06-02", "ALTO", "8-K", ["2.01"], "merger-closing",
     ["虚构公告 · 合并的监管条件已满足。Lumen Works 于 6 月 2 日完成对 Alto Systems 的收购。",
      "每股符合条件的 Alto 普通股转换为收取 26 美元现金的权利。现金对价不等于当日收盘价。"]),
]

class CachedTools:
    """Expose only the filings already released at the current simulation time."""
    def __init__(self):
        self.catalog = "example-" + digest(EXAMPLES)[:16]
        self._items, self._docs, self._bodies, self._exchanges = {}, {}, {}, {}
        for seq,(date,symbol,form,items,slug,lines) in enumerate(EXAMPLES, 1):
            cik, name = COMPANIES[symbol]
            self._exchanges[cik] = "DEMO"
            acc = f"{cik}-25-{seq:06d}"
            file = slug + ".htm"
            doc = acc + "/" + file
            when = timestamp(date + "T18:00:00+00:00").astimezone(ZoneInfo("America/New_York")).isoformat()
            self._items[acc] = dict(accession=acc, form=form, ticker=symbol, issuer_name=name,
                ciks=[cik], primary_document=file, filing_date=date, report_date=date, accepted_at=when,
                available_at=when, time_basis="simulation", index_url="demo://"+acc, item_codes=items)
            self._docs[acc] = [dict(document_id=doc, filename=file, doc_type=form,
                description="虚构公告", url="demo://"+doc, cached=True)]
            self._bodies[doc] = dict(document_id=doc, parse_status="ok", passages=lines)

    def context(self, as_of):
        _time(as_of)
        return dict(contract="sec_tools.v1", mode="offline", catalog=self.catalog, as_of=as_of)

    def samples(self):
        """Trusted local harness inventory, never returned by a tool call."""
        return [
            dict(deepcopy(r), document_ids=[d["document_id"] for d in self._docs[acc] if d["cached"]])
            for acc, r in self._items.items()
        ]

    def _search(self, rows, args):
        terms = [args["event_hint"], *args.get("terms", [])]
        for row in rows:
            key = next(d["document_id"] for d in self._docs[row["accession"]] if d["cached"])
            matches = []
            for i, line in enumerate(self._bodies[key]["passages"]):
                term = next((t for t in terms if t.casefold() in line.casefold()), None)
                if term:
                    start = max(0, line.casefold().find(term.casefold()) - 60)
                    matches.append(
                        dict(
                            field="body",
                            term=term,
                            document_id=key,
                            index=i,
                            excerpt=line[start : start + 160],
                        )
                    )
                    break
            if matches or set(row["item_codes"]).intersection(args.get("item_codes", [])):
                yield dict(row, matches=matches)

    def __call__(self, name, arguments, *, context):
        args, as_of = arguments, context["as_of"]
        require(context == self.context(as_of), "请使用对应的本地样本目录和回放时点")
        _arguments(name, args, as_of)
        visible = {k: r for k, r in self._items.items() if _time(r["available_at"]) <= _time(as_of)}
        result = dict(
            **context,
            status="ok",
            data={},
            next_cursor=None,
            next_checkpoint=None,
            coverage=dict(scope="cached_sample", through=as_of, gaps=[]),
            error=None,
            warnings=["本地虚构示例。公司名称、代码、事件与行情均为演示数据。"],
        )
        if visible:
            result["coverage"].update(
                sample_from=next(iter(visible.values()))["available_at"],
                latest_sample=next(reversed(visible.values()))["available_at"],
            )
        if name == "get_filing":
            acc = args["accession"]
            if acc not in visible:
                return dict(
                    result,
                    status="error",
                    error=dict(code="NOT_AVAILABLE", retryable=False, message="当前范围内无可用记录"),
                )
            row, docs = visible[acc], self._docs[acc]
            wanted = args.get("document_ids", [acc + "/" + row["primary_document"]])
            # This provider is offline. Only files actually held here can be
            # retrieved; a live directory may leave availability unknown.
            allowed = {d["document_id"] for d in docs if d["document_id"] in self._bodies}
            docs = [
                dict(d, availability="available" if d["document_id"] in allowed else "unavailable")
                for d in docs
            ]
            missing = [k for k in wanted if k not in allowed]
            result["data"] = dict(
                filing=row,
                documents=docs,
                missing_documents=missing,
                contents=[self._bodies[k] for k in wanted if k in allowed],
            )
            if missing:
                result["status"] = "partial"
                result["warnings"].append("部分请求的原件未缓存，未联网补取。")
            return deepcopy(result)

        rows = [r for r in reversed(visible.values()) if _matches(r, args)]
        if name == "resolve_company":
            query, companies = args["query"].strip().casefold(), {}
            for row in self._items.values():
                cik = row["ciks"][0]
                company = dict(
                    cik=cik,
                    ticker=row["ticker"],
                    name=row["issuer_name"],
                    exchange=self._exchanges[cik],
                    sic=None,
                    mapping_basis="cached_sample",
                )
                if any(query in company[k].casefold() for k in ("name", "cik", "ticker")):
                    if (
                        "exchange" not in args
                        or args["exchange"].casefold() == company["exchange"].casefold()
                    ):
                        companies.setdefault(cik, company)
            rows = list(companies.values())
            if len(rows) > 1:
                result["status"] = "ambiguous"
        elif name == "search_candidates":
            result["warnings"].append("仅按缓存文本字面和申报条目检索，未推断事件关系。")
            result["coverage"].update(
                indexed=len(rows),
                text_checked=len(rows),
                files_skipped=0,
                uncached_parts=sum(len(self._docs[r["accession"]]) - 1 for r in rows),
            )
            rows = list(self._search(rows, args))
        elif name == "trace_history":
            seed = visible.get(args["seed_accession"])
            require(seed, "回溯起点在当前时点不可用")
            since = args.get("since", (_day(seed["available_at"]) - timedelta(days=365)).isoformat())
            ciks = set(seed["ciks"])
            scope = ciks.union(args.get("related_ciks", []))
            rows = [
                dict(r, basis=["same_cik" if ciks.intersection(r["ciks"]) else "related_cik"])
                for r in rows
                if _time(r["available_at"]) < _time(seed["available_at"])
                and since <= r["filing_date"]
                and scope.intersection(r["ciks"])
            ]
        elif name == "check_updates":
            key = digest([self.catalog, sorted(args["ciks"])])
            since = args.get("since")
            if "checkpoint" in args:
                scope, _, since = args["checkpoint"].partition("@")
                require(scope == key and _time(since) <= _time(as_of), "检查点与目录、主体或时点不符")
            rows = [dict(r, change="new") for r in reversed(rows) if _time(r["available_at"]) > _time(since)]
            result["next_checkpoint"] = key + "@" + as_of
        if name in ("check_updates", "list_filings", "search_candidates"):
            last = next(reversed(self._items.values()))["available_at"]
            last = last[:10] + "T23:59:59" + last[19:]
            if (
                _time(as_of) > _time(last)
                and args.get("end_date", _day(as_of).isoformat()) > _day(last).isoformat()
            ):
                result.update(status="partial", next_checkpoint=None)
                result["coverage"].update(through=last, gaps=["after_sample"])
                result["warnings"].append("超出样本末期，无法判断此后是否有新增披露。")

        fingerprint = digest([name, context, {k: v for k, v in args.items() if k != "cursor"}])
        offset = 0
        if "cursor" in args:
            key, _, number = args["cursor"].partition("@")
            require(key == fingerprint and number.isdigit(), "请保持分页查询条件和时点一致")
            offset = int(number)
        stop = offset + args.get("page_size", 25)
        if stop < len(rows):
            result.update(next_cursor=fingerprint + "@" + str(stop), next_checkpoint=None)
        if not rows and result["status"] == "ok":
            result["status"] = "empty"
        return deepcopy(dict(result, data=dict(items=rows[offset:stop])))
