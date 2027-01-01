"""Local Chat Completions profiles and persistent daily budgets. Never store a key."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import datetime
from ipaddress import ip_address
from pathlib import Path
import re
import socket
import sqlite3
import time
from urllib.parse import urlsplit
from uuid import uuid4


OFFICIAL = {"deepseek": "https://api.deepseek.com", "openai": "https://api.openai.com/v1"}


@dataclass(frozen=True)
class Profile:
    provider: str
    model: str
    base_url: str
    action_limit: int


_profile = None
_ledger = None
_daily = 0
_action = ContextVar("approved_model_operation", default=None)


def current():
    return _profile


def _custom_url(raw):
    error = "自定义服务请使用公开的 HTTPS 接口地址，不含凭据、查询参数或片段。"
    if (not raw.isascii() or not re.fullmatch(r"https://[A-Za-z0-9.:\-]+(?:/[A-Za-z0-9._~/-]*)?", raw)
            or len(raw) > 500):
        raise ValueError(error)
    uri = urlsplit(raw)
    host = uri.hostname or ""
    try:
        port = uri.port
    except ValueError:
        raise ValueError(error) from None
    if (len(host) > 253 or "." not in host or uri.netloc.endswith(":") or port == 0
            or host.endswith((".local", ".localhost", ".internal"))
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                   for part in host.split("."))
            or any(p in (".", "..") for p in uri.path.split("/"))):
        raise ValueError(error)
    try:
        ip = ip_address(host)
    except ValueError:
        if not re.search(r"[a-z]", host.split(".")[-1]):
            raise ValueError(error) from None
    else:
        if not ip.is_global or ip.is_multicast:
            raise ValueError(error)
    return raw.rstrip("/").removesuffix("/chat/completions")


def public_connection(address, timeout, source_address=None):
    """Resolve once, connect to a public IP and verify TLS against the original hostname."""
    host, port = address
    for _, _, _, _, peer in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ip_address(peer[0])
        if ip.is_global and not ip.is_multicast:
            try:
                return socket.create_connection((str(ip), port), timeout, source_address)
            except OSError:
                continue
    raise OSError("无法连接自定义公网模型地址。")


def configure(provider, model, base_url="", action_limit=20):
    global _profile
    if not all(isinstance(x, str) for x in (provider, model, base_url)):
        raise ValueError("请检查模型配置。")
    if provider in OFFICIAL and base_url.strip().rstrip("/") in ("", OFFICIAL[provider]):
        url = OFFICIAL[provider]
    elif provider == "custom":
        url = _custom_url(base_url.strip())
    else:
        raise ValueError("官方服务不接受地址覆盖。请检查服务商选项。")
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}", model)
            or model.lower().startswith("sk-")):
        raise ValueError("请填写模型名称，不要在此处填写密钥。")
    if type(action_limit) is not int or not 1 <= action_limit <= 100000:
        raise ValueError("请设置有效的单次操作调用上限。")
    _profile = Profile(provider, model, url, action_limit)
    return asdict(_profile)


def set_budget(runtime_dir, daily_limit):
    global _ledger, _daily
    if type(daily_limit) is not int or daily_limit < 1:
        raise ValueError("每日调用上限必须是正整数。")
    root = Path(runtime_dir).expanduser().resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = root / "model_usage.sqlite3"
    with closing(sqlite3.connect(file)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS attempts(day TEXT, action TEXT, slot TEXT, t REAL, estimate INTEGER)")
        for col in ("day", "action", "slot", "t"):
            db.execute(f"CREATE INDEX IF NOT EXISTS by_{col} ON attempts({col})")
    _ledger, _daily = file, daily_limit


def _db():
    if _ledger is None or not _ledger.is_file():
        raise ValueError("未找到本机模型额度记录。")
    return sqlite3.connect(_ledger.as_uri() + "?mode=rw", uri=True, timeout=10)


def _day(now):
    return datetime.fromtimestamp(now).date().isoformat()


def usage():
    calls = 0
    if _ledger:
        with closing(_db()) as db:
            calls = db.execute("SELECT count(*) FROM attempts WHERE day=?", (_day(time.time()),)).fetchone()[0]
    return dict(calls=calls, limit=_daily, action_limit=_profile.action_limit if _profile else 0)


@contextmanager
def action():
    """Host enters once after approval. Nested actions share the same allowance."""
    if _action.get() is not None:
        yield
        return
    token = _action.set((_profile, _ledger, _daily, uuid4().hex))
    try:
        yield
    finally:
        _action.reset(token)


def require_active(profile):
    ctx = _action.get()
    if (profile is None or profile is not _profile or not ctx or ctx[0] is not profile
            or ctx[1:3] != (_ledger, _daily) or _ledger is None):
        raise ValueError("请确认当前模型服务与调用额度，再授权本次操作。")
    return ctx[3]


class Budget:
    """Reserve both allowances before every physical request, retries included."""
    daily = True

    def __init__(self, profile, scope, per_slot):
        self.profile, self.scope, self.per_slot = profile, scope, per_slot
        self.path = _ledger

    def _left(self, db, slot, now):
        operation = require_active(self.profile)
        def total(column, value):
            return db.execute(f"SELECT count(*) FROM attempts WHERE {column}=?", (value,)).fetchone()[0]
        return max(0, min(_daily - total("day", _day(now)),
                          self.profile.action_limit - total("action", operation),
                          self.per_slot - total("slot", self.scope + "/" + slot)))

    def remaining(self, slot):
        with closing(_db()) as db:
            return self._left(db, slot, time.time())

    def reserve(self, rpm, estimate, slot):
        from research.client import ModelError
        if estimate > 300000:
            raise ModelError("单次请求超出容量。")
        while True:
            with closing(_db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                now = time.time()
                if not self._left(db, slot, now):
                    raise ModelError("已到本次操作、本期公告或本日的模型调用上限。")
                count, size, oldest = db.execute(
                    "SELECT count(*), COALESCE(sum(estimate),0), min(t) FROM attempts WHERE t>?",
                    (now - 60,)).fetchone()
                if count < rpm and size + estimate <= 300000:
                    db.execute("INSERT INTO attempts VALUES(?,?,?,?,?)",
                               (_day(now), require_active(self.profile), self.scope + "/" + slot, now, estimate))
                    return
            time.sleep(max(0.1, oldest + 60.05 - now))


def probe(key):
    """One short call, no retries. The host must confirm this test first."""
    from research.client import Settings, ModelError, completion_body, send
    profile = current()
    if not profile or not isinstance(key, str) or not key.strip():
        raise ValueError("请先配置模型和 API 密钥。")
    try:
        conf = Settings(profile.base_url, profile.model, key=key, profile=profile, timeout=30)
        body = completion_body(conf, [dict(role="user", content="Reply with only OK.")], 128)
        with action():
            Budget(profile, "probe", 1).reserve(conf.rpm, len(body) + 640, uuid4().hex)
            result = send(conf, body)
        choice = result["choices"][0]
        text = choice["message"]["content"]
        if not isinstance(text, str) or not text.strip() or key in text or choice.get("finish_reason") == "length":
            raise ValueError("测试未收到可用的文本回复。请检查模型与接口协议。")
    except ModelError as error:
        raise ValueError(str(error)) from None
    except (KeyError, TypeError, IndexError, AttributeError):
        raise ValueError("接口未返回 Chat Completions 文本。") from None
    return {"ok": True, "message": "已收到模型回复。连接测试计入今日额度。"}
