"""数据集 tool adapters. Linking a candidate to an event is always a separate user action."""

from collections import OrderedDict
from copy import deepcopy
from datetime import timedelta
import json
import sqlite3
from uuid import uuid4

from common.bridge import digest, timestamp
from user.bundle import FileChoiceNeeded
from user.sec import SecGateway, _day
from user.secdesk.vendor.sec_tools import call_tool


class ArchiveGateway(SecGateway):
    """Some 数据集 samples consist solely of an exhibit. Never relabel it as a primary."""

    def call(self, name, arguments, *, context):
        result = super().call(name, arguments, context=context)
        if name == "get_filing" and "document_ids" not in arguments:
            data = result["data"]
            if data.get("missing_documents") and not data.get("contents"):
                readable = [doc["document_id"] for doc in data["documents"]
                            if doc.get("availability") == "available"]
                if readable:
                    # Read only files that the as-of 数据集 catalogue explicitly made available.
                    result = super().call(name, dict(arguments, document_ids=
                        list(dict.fromkeys(data["missing_documents"] + readable))), context=context)
                    result["warnings"].append("本期只保存了附件，未取得主文，段号对应所附原件。")
        return result

    def document(self, accession, *, context, document_ids=None, include_primary=None, selector=None):
        try:
            return super().document(accession, context=context, document_ids=document_ids,
                                    include_primary=include_primary, selector=selector)
        except FileChoiceNeeded as exc:
            if document_ids is not None or include_primary is False:
                raise
            docs = [d["document_id"] for d in exc.choice["documents"]
                    if d.get("availability") == "available"]
            if not docs:
                raise
            return super().document(accession, context=context, document_ids=docs, include_primary=True)


def _failure(ctx, code, message):
    return dict(ctx, status="error", data={}, next_cursor=None, next_checkpoint=None,
                coverage=dict(scope="sec-live", through=None, gaps=[code]), warnings=[],
                error=dict(code=code, retryable=True, message=message))


class LiveTools:
    """Add trace_history and check_updates to 数据集's four network tools.

    Use the same issuer directory as list_filings. Reconcile the full watched
    interval with the last complete inventory, including late index additions.
    Only SEC directory metadata changes are observable without fetching bodies.
    """

    def __init__(self, folder, provider=call_tool):
        self.api = provider
        self.monitor_lookup = None
        self.pages = OrderedDict()
        self.clock = OrderedDict()
        self.db = sqlite3.connect(folder/"directory.sqlite3", check_same_thread=False, timeout=10)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS filing (id TEXT PRIMARY KEY, metadata TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS checkpoint (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL);
        """)

    def close(self):
        self.db.close()

    def _known(self, key):
        row = self.db.execute("SELECT metadata FROM filing WHERE id=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _cache(cache, token, data):
        cache[token] = data
        while len(cache) > 64:
            cache.popitem(last=False)

    def _call(self, name, args, ctx):
        # 数据集's ten-minute pagination cursor is bound to the exact original clock.
        first = self.clock.get(args.get("cursor"), ctx["as_of"])
        if timestamp(first) > timestamp(ctx["as_of"]):
            return _failure(ctx, "INVALID_CURSOR", "当前资料时点早于目录。")
        out = self.api(name, args, context=dict(ctx, as_of=first))
        if first != ctx["as_of"]:
            out = deepcopy(out)
            out["coverage"]["snapshot_as_of"] = first
            out["as_of"] = ctx["as_of"]
        if out.get("next_cursor"):
            self._cache(self.clock, out["next_cursor"], first)
        rows = [r for r in out["data"].get("items", []) if r.get("accession")]
        if out["data"].get("filing"):
            rows.append(out["data"]["filing"])
        if rows:
            with self.db:
                self.db.executemany("INSERT OR REPLACE INTO filing VALUES (?,?)",
                                    ((r["accession"], json.dumps(r)) for r in rows))
        return out

    def _list(self, query, ctx):
        # Walk one frozen issuer directory. Never move the checkpoint on a gap.
        req = dict(query, page_size=100)
        seen, rows = set(), []
        expected, incomplete = None, False
        while True:
            out = self._call("list_filings", req, ctx)
            if out["status"] == "error":
                break
            page = out["data"].get("items")
            coverage = out["coverage"]
            total = coverage.get("total")
            # A later good page cannot repair an earlier gap. A complete empty
            # index must be distinguishable from a missing or truncated list.
            if (not isinstance(page, list) or out["status"] not in ("ok", "empty")
                    or not coverage.get("through") or coverage.get("gaps")
                    or (out["status"] == "empty" and page)
                    or coverage.get("offset", len(rows)) != len(rows)
                    or (total is not None and (type(total) is not int or total < 0
                        or (expected is not None and total != expected)))):
                incomplete = True
            if type(total) is int:
                expected = total
            rows.extend(page if isinstance(page, list) else [])
            token = out.get("next_cursor")
            if not token:
                break
            if token in seen:
                out = _failure(ctx, "REPEATED_PAGE", "公司目录重复分页，下次将从原检查点重试。")
                break
            seen.add(token)
            req["cursor"] = token
        if out["status"] == "error" and rows:
            out.update(status="partial", warnings=out["warnings"]+[out["error"]["message"]])
        if (out["status"] != "error" and (incomplete
                or (expected is not None and len(rows) != expected)
                or len({r["accession"] for r in rows}) != len(rows))):
            out["status"] = "partial"
            out["coverage"].setdefault("gaps", []).append("issuer_inventory")
            out["warnings"].append("本次公司目录不完整，候选状态仍以上次完整核对为准。")
        return out, rows

    def __call__(self, name, arguments, *, context):
        if name in ("trace_history", "check_updates"):
            return self._scan(name, arguments, context)
        out = self._call(name, arguments, context)
        # 数据集 forgets recent filing locators after a day. Revalidate the
        # requested ID against its original issuer/date before reopening it.
        if name == "get_filing" and (out.get("error") or {}).get("code") == "NOT_AVAILABLE":
            seed = self._known(arguments["accession"])
            if not seed and self.monitor_lookup:
                seed = self.monitor_lookup(arguments["accession"])
            if seed and timestamp(seed["available_at"]) <= timestamp(context["as_of"]):
                query = dict(ciks=seed["ciks"], start_date=seed["filing_date"], end_date=seed["filing_date"])
                _, rows = self._list(query, context)
                if any(r["accession"] == seed["accession"] for r in rows):
                    return self._call(name, arguments, context)
        return out

    def _scan(self, name, args, ctx):
        key = digest([name, {k:v for k,v in args.items() if k != "cursor"}])
        size = args.get("page_size", 25)
        if args.get("cursor"):
            page = self.pages.get(args["cursor"])
            if not page or page[0] != key or timestamp(page[1]["as_of"]) > timestamp(ctx["as_of"]):
                return _failure(ctx, "INVALID_CURSOR", "请重新查看同一范围的候选目录。")
            _, out, rows, offset = page
            return self._page(ctx, key, out, rows, offset, size)
        if name == "trace_history":
            seed = self._known(args["seed_accession"])  # Gateway validated this seed in the same context.
            if not seed or timestamp(seed["available_at"]) > timestamp(ctx["as_of"]):
                return _failure(ctx, "NOT_AVAILABLE", "请在本期重新打开起始公告。")
            end = _day(seed["available_at"])
            start = args.get("since", (end - timedelta(days=365)).isoformat())
            ciks = sorted(set(seed["ciks"] + args.get("related_ciks", [])))
            query = dict(ciks=ciks, start_date=min(start, end.isoformat()), end_date=end.isoformat())
            out, rows = self._list(query, ctx)
            rows = [dict(r, basis=["same_cik" if set(r["ciks"]) & set(seed["ciks"]) else "related_cik"])
                    for r in rows if r["filing_date"] >= start
                    and timestamp(r["available_at"]) < timestamp(seed["available_at"])]
        else:
            out, rows = self._updates(args, ctx)
        if out["status"] == "error":
            return out
        if out["status"] != "partial":
            out["status"] = "ok" if rows else "empty"
        return self._page(ctx, key, out, rows, 0, size)

    def _page(self, ctx, key, base, rows, offset, size):
        stop = offset + size
        out = dict(base, as_of=ctx["as_of"], data=dict(items=rows[offset:stop]), next_cursor=None,
                   coverage=dict(base["coverage"], total=len(rows), offset=offset, page_size=size))
        if stop < len(rows):
            token = uuid4().hex
            self._cache(self.pages, token, (key, base, rows, stop))
            out.update(next_cursor=token, next_checkpoint=None)
            out.pop("issuer_inventory", None)  # Commit only with the last page of changes.
        return out

    def _updates(self, args, ctx):
        ciks = sorted(args["ciks"])
        old = dict(ciks=ciks, since=args.get("since"), fingerprints={})
        if "checkpoint" in args:
            row = self.db.execute("SELECT snapshot FROM checkpoint WHERE id=?", (args["checkpoint"],)).fetchone()
            old = json.loads(row[0]) if row else None
            if not old or old["ciks"] != ciks or timestamp(old["since"]) > timestamp(ctx["as_of"]):
                return _failure(ctx, "CHECKPOINT_EXPIRED", "检查点已失效，请重查跟踪期目录。"), []
        since = old["since"]
        query = dict(ciks=ciks, start_date=_day(since).isoformat(), end_date=_day(ctx["as_of"]).isoformat())
        out, rows = self._list(query, ctx)
        if out["status"] == "error":
            return out, []
        # A relisted accession may also carry a correction. Keep its last
        # observed hash separate from the current directory membership.
        previous = {**old.get("absent", {}), **old["fingerprints"]}
        saved, changes = {}, []
        for row in reversed(rows):
            if timestamp(row["available_at"]) <= timestamp(since):
                continue
            acc = row["accession"]
            fingerprint = digest([row.get(k) for k in
                                  ("form","primary_document","filing_date","report_date","accepted_at","item_codes")])
            if acc not in previous:
                changes.append(dict(row, change="new"))
            elif previous[acc] != fingerprint:
                changes.append(dict(row, change="revision", revision=fingerprint, change_at=ctx["as_of"]))
            saved[acc] = fingerprint
        out["coverage"]["change_scope"] = "issuer_index_metadata"
        out["next_checkpoint"] = None
        if out["status"] in ("ok", "empty") and not out["coverage"].get("gaps"):
            # Local reconciliation only. Do not copy the full index into
            # event history, model prompts or the client-facing coverage.
            out["issuer_inventory"] = dict(since=since, rows=rows)
            absent = {k: v for k, v in previous.items() if k not in saved}
            state = dict(old, fingerprints=saved, absent=absent)
            token = digest(state)
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO checkpoint VALUES (?,?)", (token, json.dumps(state)))
            out["next_checkpoint"] = token
        return out, changes
