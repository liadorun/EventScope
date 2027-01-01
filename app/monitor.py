"""个人公司关注。只调用 SEC 公司和申报目录工具，不读正文，不调用模型。

同一个本机用户在查阅与研究模式共享关注列表。模拟与真实目录分开存储。
手动检查和定时检查共用一个后台线程，网络等待期间仍可读缓存、移除公司。
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
from zoneinfo import ZoneInfo

from common.bridge import timestamp
from user.sec import SecGateway
from user.secdesk.vendor.sec_tools import call_tool


_NY = ZoneInfo("America/New_York")
_INTERVALS = (0, 15, 30, 60)
_CIK = re.compile(r"[0-9]{10}")
_WINDOW_DAYS = 30
_PAGE_SIZE = 50
_SERVICE_ISSUES = {
    "NETWORK": "网络异常或请求超时",
    "RATE_LIMIT": "SEC 暂限访问，请稍后重试",
    "CONFIG": "请检查 SEC 联系标识",
    "SEC_HTTP_403": "SEC 拒绝访问，请核对联系标识并稍后重试",
    "SEC_BLOCKED": "SEC 返回访问提示",
    "CACHE_IO": "请检查本机缓存目录的可写权限",
}

# 公司申报目录没有正文。保留命中原因，尤其是也可用于其他目的的注册表单。
_FORMS = {
    "并购": {"S-4", "F-4", "425", "DEFM14A", "PREM14A", "SC 13E3"},
    "分拆": {"10-12B", "10-12G"},
    "要约回购": {"SC TO-I"},
    "要约收购": {"SC TO-T", "SC TO-C", "SC 14D9"},
}
_ITEMS = {"1.01": "重大合同", "1.02": "重大合同", "1.03": "破产", "2.01": "资产交易",
          "5.01": "控制权变化"}
# 只提示该事项涉及的程序或权利。登记表、投票事项都不能单独证明交易已完成。
_EXTENDED_ITEMS = {
    **_ITEMS,
    "2.04": "债务偿付条件变化",
    "2.05": "退出或处置计划",
    "3.01": "上市资格",
    "3.03": "持有人权利变动",
    "5.07": "持有人表决",
}
_TERMS = {
    "并购": r"\b(?:mergers?|acquisitions?|takeover|business combination|plan of arrangement)\b|并购|收购|合并",
    "分拆": r"\b(?:spin[ -]?offs?|split[ -]?offs?|spin[ -]?out|separation and distribution)\b|分拆|拆分",
    "破产": r"\b(?:bankrupt(?:cy)?|chapter (?:7|11|15)|insolvency|receivership)\b|破产",
    "要约回购": r"\b(?:issuer tender offer|self[ -]?tender|dutch auction|repurchase tender offer)\b|要约回购",
    "回购": r"\b(?:repurchases?|buy[ -]?backs?)\b|回购",
    "要约收购": r"\btender offer\b|要约收购",
}


def classify(filing, *, legacy=False):
    """只读申报目录。legacy 供同一批目录的新旧规则对照，不改变工作台设置。

    specific 有具体线索，review 仅提示核对原文，none 无标签。三类均进入完整目录。
    """
    labels, reasons = [], []
    item_rules = _ITEMS if legacy else _EXTENDED_ITEMS
    current_items = set()

    def add(kind, reason):
        label = kind + "线索"
        if label not in labels:
            labels.append(label)
        if reason not in reasons:
            reasons.append(reason)

    forms = filing.get("forms") or []
    if isinstance(forms, str):
        forms = [forms]
    for raw in [filing.get("form"), *forms]:
        form = str(raw or "").upper().strip().removesuffix("/A")
        for kind, codes in _FORMS.items():
            if form in codes:
                if not legacy and form in {"10-12B", "10-12G"}:
                    add("证券注册", "表单 " + form + "，是否涉及分拆请核对原文")
                else:
                    add(kind, "表单 " + form)
        if form == "8-K":
            codes = filing.get("item_codes") or []
            if isinstance(codes, str):
                codes = re.split(r"[,;\s]+", codes)
            for code in codes:
                if code in item_rules:
                    add(item_rules[code], "8-K Item " + code)
                current_items.add(code)
    text = " ".join(str(filing.get(field) or "") for field in
                    ("title", "description", "primary_description", "primaryDocDescription", "primary_document"))
    text = " ".join(text.replace("_", " ").split())
    for kind, pattern in _TERMS.items():
        if kind in {"回购", "要约收购"} and "要约回购线索" in labels:
            continue
        hit = re.search(pattern, text, re.I)
        if hit:
            add(kind, "目录关键词 “" + hit[0] + "”")
    if labels:
        return dict(labels=labels, reasons=reasons, tier="specific")
    if not legacy:
        if "8.01" in current_items:
            return dict(labels=["其他事项待核"], tier="review",
                        reasons=["8-K Item 8.01 未指明具体事项，请查阅原文及相关附件"])
        if {"7.01", "9.01"} <= current_items:
            return dict(labels=["披露材料待核"], tier="review",
                        reasons=["8-K 同列 Item 7.01 和 9.01，请核对披露内容及附件目录"])
    return dict(labels=[], reasons=[], tier="none")


def _symbols(value):
    if isinstance(value, str):
        value = [v for v in re.split(r"[\s,;，；、]+", value) if v]
    if (not isinstance(value, list) or not 1 <= len(value) <= 200 or
            not all(isinstance(v, str) and 0 < len(v.strip()) <= 100 for v in value)):
        raise ValueError("每次可输入 1 至 200 个股票代码或 CIK。")
    return list(dict.fromkeys(v.strip().upper() for v in value))


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _company(symbol, result):
    """仅接受唯一匹配。SEC 模糊搜索可能仅得到一项无关的名称子串。"""
    cik = symbol.zfill(10) if re.fullmatch(r"[0-9]{1,10}", symbol) else None
    matches = {}
    for item in result["data"].get("items", []):
        name, ticker = item["name"], item.get("ticker") or ""
        if cik == item["cik"] or symbol == ticker.upper() or symbol == name.upper():
            matches[item["cik"]] = dict(cik=item["cik"], ticker=ticker or item["cik"], name=name)
    if len(matches) != 1 or result.get("next_cursor"):
        raise ValueError("未找到唯一公司，请核对股票代码或改用 CIK。")
    return next(iter(matches.values()))


class Monitor:
    def __init__(self, root, source="sec", *, tools=None, clock=None):
        if source not in ("history", "sec") or (source == "history" and tools is None):
            raise ValueError("模拟来源需要本地公告目录。")
        self.source = source
        self._tools = call_tool if tools is None else tools
        self._gateway = SecGateway(self._tools)
        self._clock = clock or _now
        self._condition = threading.Condition()
        self._worker = None
        self._closed = self._queued = self._busy = False
        root = Path(root)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._db = sqlite3.connect(root / ("monitor-" + source + ".sqlite3"), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS company (
                id INTEGER PRIMARY KEY AUTOINCREMENT, cik TEXT UNIQUE, ticker TEXT, name TEXT
            );
            CREATE TABLE IF NOT EXISTS filing (
                company_id INTEGER REFERENCES company(id) ON DELETE CASCADE,
                accession TEXT, available INTEGER, filing_date TEXT, body TEXT, PRIMARY KEY(company_id, accession)
            );
            CREATE INDEX IF NOT EXISTS recent ON filing(available DESC);
            CREATE TABLE IF NOT EXISTS summary (id INTEGER PRIMARY KEY, data TEXT);
        """)
        saved = self._db.execute("SELECT data FROM summary WHERE id=1").fetchone()
        self._meta = json.loads(saved[0]) if saved else dict(
            minutes=0, status="idle", last_check=None, last_success=None, added=0, errors=[])
        self._next = None
        self._schedule()

    def _save(self):
        self._db.execute("INSERT OR REPLACE INTO summary VALUES (1, ?)", (json.dumps(self._meta),))

    def _cutoff(self):
        instant = self._clock()
        if isinstance(instant, str):
            instant = timestamp(instant)
        if instant.tzinfo is None:
            raise ValueError("资料时点须带时区。")
        return instant.astimezone(_NY)

    def _context(self, cutoff):
        if self.source == "history":
            return self._tools.context(cutoff.isoformat())
        return dict(contract="sec_tools.v1", mode="live", catalog="sec-live", as_of=cutoff.isoformat())

    def _schedule(self):
        minutes = self._meta["minutes"]
        self._next = None
        if minutes and self._db.execute("SELECT 1 FROM company LIMIT 1").fetchone():
            last = self._meta["last_check"]
            self._next = timestamp(last) + timedelta(minutes=minutes) if last else _now()

    def start(self):
        with self._condition:
            if self._closed:
                raise ValueError("公司关注服务已关闭。")
            if self._worker is None:
                self._worker = threading.Thread(target=self._loop, daemon=True, name="company-monitor")
                self._worker.start()

    def close(self):
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
        if self._worker is not None:
            self._worker.join()
        with self._condition:
            self._db.close()

    def _companies(self):
        return self._db.execute("SELECT * FROM company ORDER BY ticker, cik").fetchall()

    def lookup(self, accession):
        """Only previously listed SEC metadata may seed an expired locator."""
        with self._condition:
            if self._closed or self.source!="sec":
                return None
            row=self._db.execute(
                "SELECT body FROM filing WHERE accession=? AND available<=? LIMIT 1",
                (accession,self._cutoff().timestamp())).fetchone()
            return json.loads(row[0]) if row else None

    def state(self, *, page=1, label=""):
        """Filter the complete visible catalogue before taking a page, including older matches."""
        if type(page) is not int or page < 1 or not isinstance(label, str) or len(label)>64:
            raise ValueError("请检查页码和筛选条件。")
        with self._condition:
            if self._closed:
                raise ValueError("公司关注服务已关闭。")
            companies = [dict(cik=r["cik"], ticker=r["ticker"], name=r["name"]) for r in self._companies()]
            # Same accession can appear under more than one watched issuer.
            limit = self._cutoff().timestamp()
            rows = self._db.execute("""
                SELECT accession, body FROM filing WHERE available<=?
                ORDER BY available DESC, accession DESC, company_id ASC
            """, (limit,))
            # One row per filing, deterministic even for a shared accession. Read
            # only local metadata. Keep the requested page and current tail in memory.
            seen, labels, items, tail = set(), set(), [], []
            matched = 0
            for accession, body in rows:
                if accession in seen:
                    continue
                seen.add(accession)
                row = json.loads(body)
                if "tier" not in row:
                    row.update(classify(row))
                labels.update(row["labels"])
                if label and label not in row["labels"]:
                    continue
                if matched % _PAGE_SIZE == 0:
                    tail = []
                tail.append(row)
                if matched // _PAGE_SIZE == page - 1:
                    items.append(row)
                matched += 1
            pages = max(1, (matched + _PAGE_SIZE - 1) // _PAGE_SIZE)
            if page > pages:  # A refresh may have removed the last page.
                page, items = pages, tail
            busy = self._busy or self._queued
            return dict(self._meta, ok=True, companies=companies, items=items, total=len(seen), source=self.source,
                        page=page, pages=pages, page_size=_PAGE_SIZE, label=label, matched=matched, labels=sorted(labels),
                        busy=busy, next_check=self._next.isoformat() if self._next and not busy else None,
                        message="正在检查公告目录。" if busy else "", errors=list(self._meta["errors"]))

    def _resolve(self, symbols):
        context = self._context(self._cutoff())
        companies, errors = [], []
        for symbol in symbols:
            if self._closed:
                raise ValueError("公司关注服务已关闭。")
            # SEC's share-class separator is typically a dash, e.g. BRK-B.
            if re.fullmatch(r"[A-Z]{1,6}\.[A-Z]", symbol):
                symbol = symbol.replace(".", "-")
            try:
                result = self._gateway.call("resolve_company", {"query": symbol}, context=context)
                if result["status"] in ("error", "partial"):
                    code = (result.get("error") or {}).get("code", "")
                    errors.append(symbol + " " + _SERVICE_ISSUES.get(code, "公司目录暂不可用") + "。")
                    if code in _SERVICE_ISSUES:
                        errors.append("未处理的代码请稍后再试。")
                        break
                    continue
                companies.append(_company(symbol, result))
            except (KeyError, AttributeError, TypeError, ValueError):
                errors.append(symbol + " 未找到唯一匹配，请核对股票代码或 CIK。")
            except OSError:
                errors.append("公司目录连接失败，未处理的代码请稍后再试。")
                break
        return companies, errors

    def action(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("请选择公司关注操作。")
        op = payload.get("action")
        message = ""
        if op == "add":
            companies, errors = self._resolve(_symbols(payload.get("symbols")))
        with self._condition:
            self.start()
            if op == "add":
                with self._db:
                    before = self._db.total_changes
                    self._db.executemany("INSERT OR IGNORE INTO company(cik,ticker,name) VALUES (:cik,:ticker,:name)",
                                         companies)
                    added = self._db.total_changes - before
                if added:
                    self._queued = True
                message = f"新增关注 {added} 家。" + " ".join(errors)
            elif op == "remove":
                ciks = _symbols(payload.get("ciks"))
                if not all(_CIK.fullmatch(v) for v in ciks):
                    raise ValueError("请使用十位 CIK 移除关注。")
                with self._db:
                    count = self._db.executemany("DELETE FROM company WHERE cik=?", [(v,) for v in ciks]).rowcount
                    if not self._companies():
                        self._queued = False
                        self._meta.update(status="idle", last_check=None, last_success=None, errors=[], added=0)
                        self._save()
                message = f"已移除 {count} 家关注。"
            elif op == "interval":
                minutes = payload.get("minutes")
                if type(minutes) is not int or minutes not in _INTERVALS:
                    raise ValueError("请选择手动检查或 15、30、60 分钟。")
                with self._db:
                    self._meta["minutes"] = minutes
                    self._save()
                message = f"每 {minutes} 分钟检查一次。" if minutes else "已切换为手动检查。"
            elif op == "poll":
                if not self._companies():
                    message = "请先添加关注公司。"
                elif not self._busy:
                    self._queued = True
            else:
                raise ValueError("未知的公司关注操作。")
            self._schedule()
            self._condition.notify_all()
            result = self.state()
            if message:
                result["message"] = message
            return result

    def _loop(self):
        while True:
            with self._condition:
                if self._closed:
                    return
                wait = (self._next - _now()).total_seconds() if self._next else None
                if not self._queued and (wait is None or wait > 0):
                    self._condition.wait(wait)
                    continue
                self._queued = False
                self._busy = True
            try:
                self._check()
            except Exception:
                # Keep the scheduler alive. Network exceptions can contain private request details.
                with self._condition:
                    self._meta.update(last_check=_now().isoformat(), status="error", added=0,
                                      errors=["本轮检查中断，请核对网络、联系标识和缓存目录。"])
            finally:
                with self._condition:
                    self._busy = False
                    self._schedule()
                    self._condition.notify_all()

    def _collect(self, company, ctx, start, end):
        # SEC already caches and rate-limits per CIK. Request issuers separately so
        # stopping does not wait for a 50-company batch, and gaps name the issuer.
        args = dict(ciks=[company["cik"]], start_date=start, end_date=end, page_size=100)
        rows, seen, warning = [], set(), ""
        expected = None
        while not self._closed:
            try:
                result = self._gateway.call("list_filings", args, context=ctx)
            except (ValueError, KeyError, TypeError, OSError):
                return rows, "连接或目录校验失败", True
            if result["status"] == "error":
                code = (result.get("error") or {}).get("code", "")
                return rows, _SERVICE_ISSUES.get(code, "申报目录不可用"), code in _SERVICE_ISSUES
            coverage = result["coverage"]
            page = result["data"].get("items")
            if not isinstance(page, list):
                return rows, "未取得完整的申报列表", False
            if result["status"] not in ("ok", "empty") or coverage.get("gaps") or not coverage.get("through"):
                warning = "部分申报目录未取得"
            if "total" in coverage:
                total = coverage["total"]
                if type(total) is not int or total < 0 or (expected is not None and total != expected):
                    warning = "目录总数异常，未完整取得"
                expected = total
            if coverage.get("offset", len(rows)) != len(rows) or (result["status"] == "empty" and page):
                warning = "目录分页异常，未完整取得"
            for item in page:
                row = dict(item, **classify(item))
                row["ticker"] = item.get("ticker") or company["ticker"]
                row["issuer_name"] = item.get("issuer_name") or company["name"]
                rows.append((company["id"], row["accession"], timestamp(row["available_at"]).timestamp(), row["filing_date"],
                             json.dumps(row, ensure_ascii=False)))
            cursor = result.get("next_cursor")
            if not cursor:
                break
            if cursor in seen:
                warning = "目录分页重复，未完整取得"
                break
            seen.add(cursor)
            args["cursor"] = cursor
        if expected is not None and len({r[1] for r in rows}) != expected:
            warning = "申报号数量与目录总数不符"
        return rows, warning, False

    def _check(self):
        cutoff = self._cutoff()
        ctx = self._context(cutoff)
        start_day = cutoff.date() - timedelta(days=_WINDOW_DAYS - 1)
        start = "1900-01-01" if self.source == "history" else start_day.isoformat()
        with self._condition:
            companies = self._companies()
            before = {r[0] for r in self._db.execute("SELECT DISTINCT accession FROM filing")}
        errors, seen = [], set()
        completed = 0
        for company in companies:
            with self._condition:
                if self._closed:
                    return
                if not self._db.execute("SELECT 1 FROM company WHERE id=?", (company["id"],)).fetchone():
                    continue
            rows, warning, stop = self._collect(company, ctx, start, cutoff.date().isoformat())
            with self._condition, self._db:
                # An issuer removed and added during an in-flight request gets a new id.
                if not self._db.execute("SELECT 1 FROM company WHERE id=?", (company["id"],)).fetchone():
                    continue
                if not warning:
                    completed += 1
                    # This issuer's complete snapshot replaces even in-window withdrawals.
                    # Delete + insert share one transaction, including an empty result.
                    # A shared accession remains visible through its other issuer(s).
                    self._db.execute("DELETE FROM filing WHERE company_id=?", (company["id"],))
                else:
                    errors.append(company["ticker"] + " " + warning + "，已保留缓存。")
                self._db.executemany("INSERT OR REPLACE INTO filing VALUES (?,?,?,?,?)", rows)
                seen.update(r[1] for r in rows)
                if stop:
                    if company is not companies[-1]:
                        errors.append("本轮未完成剩余公司检查，请稍后重试。")
                    break
        with self._condition, self._db:
            if not self._companies():
                return
            status = ("partial" if completed or seen else "error") if errors else "ok"
            now = _now().isoformat()
            self._meta.update(status=status, last_check=now, added=len(seen - before), errors=errors)
            if not errors:
                self._meta.update(last_success=now)
            self._save()
