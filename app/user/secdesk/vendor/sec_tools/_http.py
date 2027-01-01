"""Limited, on-demand access to SEC public data. No import-time I/O."""
import gzip
import io
import json
import os
import re
import sqlite3
import zlib
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

_LIMIT = 24 * 1024 * 1024
_lock = threading.Lock()
_next = 0.0


class Problem(Exception):
    def __init__(self, code, message, retryable=False):
        super().__init__(message)
        self.code, self.retryable = code, retryable

    def info(self):
        return dict(code=self.code, message=str(self), retryable=self.retryable)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def allowed(url):
    if re.fullmatch(r"https://www\.sec\.gov/cgi-bin/browse-edgar\?action=getcurrent&owner=include&start=[0-9]+&count=100&output=atom", url):
        return True
    u = urlsplit(url)
    if (u.scheme != "https" or u.fragment or u.query or ".." in u.path
            or not re.fullmatch(r"/[a-zA-Z0-9._/-]+", u.path)):
        return False
    if u.netloc == "data.sec.gov":
        return bool(re.fullmatch(r"/submissions/CIK[0-9]{10}(-submissions-[0-9]+)?\.json", u.path))
    return u.netloc == "www.sec.gov" and (
        u.path == "/files/company_tickers_exchange.json" or
        re.fullmatch(r"/Archives/edgar/daily-index/[0-9]{4}/QTR[1-4]/master[.][0-9]{8}[.]idx", u.path) is not None or
        re.fullmatch(r"/Archives/edgar/data/[0-9]+/[0-9]{18}/[a-zA-Z0-9_][a-zA-Z0-9._-]*", u.path)
        is not None)


def _seconds(value):
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return 0


def _read(stream):
    data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise Problem("TOO_LARGE", "单件超过 24 MiB。")
    return data


def request(url, agent):
    req = Request(url, headers={"User-Agent": agent, "Accept-Encoding": "gzip, identity"})
    with build_opener(_NoRedirect).open(req, timeout=18) as r:
        if r.geturl() != url or r.getcode() != 200:
            raise Problem("BAD_RESPONSE", "SEC 响应不完整或地址异常。", True)
        body = _read(r)
        length = r.headers.get("Content-Length")
        if length and length.isdigit() and len(body) != int(length):
            raise Problem("TRUNCATED", "SEC 文件长度与响应头不符。", True)
        if r.headers.get("Content-Encoding", "").lower() == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as fp:
                body = _read(fp)
        head = body[:12000].lower()
        if not body.strip() or any(x in head for x in (
                b"undeclared automated tool", b"request rate threshold exceeded",
                b"<title>access denied", b"<title>sec.gov | page not found")):
            raise Problem("SEC_BLOCKED", "SEC 返回空文或访问提示页，请稍后重试。", True)
        if url.endswith(".json"):
            try:
                json.loads(body)
            except (UnicodeError, ValueError):
                raise Problem("BAD_RESPONSE", "SEC 未返回有效 JSON。", True)
        return body, r.headers.get("Last-Modified") or ""


class Client:
    """One short-lived SQLite connection per operation; never store request headers."""
    def __init__(self):
        self.agent = os.environ.get("SEC_USER_AGENT", "").strip()
        if (not self.agent.isascii() or not self.agent.isprintable() or
                not re.search(r"\S+\s+.*(?:[^\s@]+@[^\s@]+\.\w+|https://[^\s)]+)", self.agent)):
            raise Problem("CONFIG", "请设置 SEC_USER_AGENT，使用英文项目或机构名及真实邮箱或联系网址。")
        base = os.environ.get("EVENTSCOPE_SEC_CACHE") or (Path.home() / ".cache" / "eventscope-sec-v1")
        base = Path(base).expanduser()
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = str((base / "edgar-v1.sqlite3").resolve())
        self.refresh = os.environ.get("EVENTSCOPE_SEC_REFRESH") == "1"
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS responses (
                    url TEXT PRIMARY KEY, fetched REAL, modified TEXT, body BLOB);
                CREATE TABLE IF NOT EXISTS filings (
                    accession TEXT PRIMARY KEY, saved REAL, metadata TEXT);
                CREATE TABLE IF NOT EXISTS throttle (id INTEGER PRIMARY KEY, until REAL);
                INSERT OR IGNORE INTO throttle VALUES(1,0);
            """)
            db.execute("DELETE FROM responses WHERE fetched < ?", (time.time()-86400*2,))
            db.execute("DELETE FROM filings WHERE saved < ?", (time.time()-86400,))

    def connect(self):
        return sqlite3.connect(self.path, timeout=6)

    def remember(self, rows):
        stamp = time.time()
        with closing(self.connect()) as db, db:
            db.executemany("INSERT OR REPLACE INTO filings VALUES(?,?,?)", (
                (r["accession"], stamp, json.dumps(r, ensure_ascii=False)) for r in rows))

    def known(self, acc):
        with closing(self.connect()) as db:
            r = db.execute("SELECT metadata FROM filings WHERE accession=? AND saved>=?",
                           (acc, time.time()-86400)).fetchone()
        return json.loads(r[0]) if r else None

    def throttle(self, pause=0):
        global _next
        with _lock, closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            until = db.execute("SELECT until FROM throttle WHERE id=1").fetchone()[0]
            if pause:
                _next = max(_next, time.monotonic() + pause)
                until = max(until, time.time() + pause)
            else:
                delay = max(until-time.time(), _next-time.monotonic())
                if delay > 4:
                    raise Problem("RATE_LIMIT", "SEC 请求冷却中，请稍后再试。", True)
                if delay > 0:
                    time.sleep(delay)
                _next = time.monotonic()+0.34
                until = time.time()+0.34
            db.execute("UPDATE throttle SET until=? WHERE id=1", (until,))

    def fetch(self, url, ttl=3600):
        if not allowed(url):
            raise Problem("UNSAFE_LINK", "不支持该来源或文件路径。")
        if not self.refresh:
            with closing(self.connect()) as db:
                row = db.execute("SELECT body, modified, fetched FROM responses "
                                 "WHERE url=? AND fetched>?", (url, time.time()-ttl)).fetchone()
            if row:
                return row
        for attempt in range(2):
            self.throttle()
            try:
                body, modified = request(url, self.agent)
                fetched = time.time()
                break
            except HTTPError as exc:
                code, wait = exc.code, _seconds(exc.headers.get("Retry-After") if exc.headers else None)
                exc.close()
                if code in (403, 429) or wait > 4:
                    self.throttle(max(wait, 60))
                    raise Problem("RATE_LIMIT" if code == 429 else "SEC_HTTP_"+str(code),
                                  "SEC 暂限访问，已暂停请求，请检查联系标识或稍后再试。", True)
                if code not in (408, 500, 502, 503, 504) or attempt:
                    raise Problem("SEC_HTTP_"+str(code), "SEC HTTP "+str(code), code >= 500 or code == 408)
                time.sleep(max(1.0, wait))
            except (OSError, URLError, HTTPException, EOFError, zlib.error):
                if attempt:
                    raise Problem("NETWORK", "SEC 请求超时或网络异常。", True)
                time.sleep(1.0)
            except Problem as exc:
                if exc.code == "SEC_BLOCKED":
                    self.throttle(60)
                raise
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO responses VALUES(?,?,?,?)",
                       (url, fetched, modified, body))
        return body, modified, fetched

    def json(self, url, ttl):
        body, _, fetched = self.fetch(url, ttl)
        return json.loads(body), datetime.fromtimestamp(fetched, timezone.utc)

