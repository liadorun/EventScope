"""Opt-in Chat Completions transport, limits and minimal usage accounting."""
import http.client
import json
import sqlite3
import time
import providers
from pathlib import Path
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from threading import Lock


BASE = "https://offline.invalid/v1"
MODEL = "offline"
DEFAULT_WIRE_BYTES = 24_500
# Leave room for output and overhead under the existing rolling reservation.
FULL_WIRE_BYTES = 280_000


class ModelError(RuntimeError):
    """Only pass fixed, credential-free messages to this exception."""


@dataclass(frozen=True)
class Settings:
    url: str
    model: str
    key: str = field(repr=False, default="")
    max_calls: int = 8
    rpm: int = 10
    output: int = 2600
    timeout: int = 80
    per_filing: int = 4
    max_wire_bytes: int = DEFAULT_WIRE_BYTES
    planned: bool = False
    profile: object = field(default=None, repr=False)

    def __post_init__(self):
        if self.max_wire_bytes not in (DEFAULT_WIRE_BYTES, FULL_WIRE_BYTES):
            raise ModelError("请求体大小配置无效。")
        if self.profile is not None:
            if (self.profile is not providers.current() or self.url != self.profile.base_url
                    or self.model != self.profile.model):
                raise ModelError("模型地址或名称与本次授权不符。")
        elif self.url.rstrip("/") != BASE or self.model != MODEL:
            raise ModelError("请先在本机配置并确认模型服务。")
        if (type(self.planned) is not bool or type(self.per_filing) is not int or
                type(self.max_calls) is not int or min(self.per_filing,self.max_calls)<1 or
                (not self.planned and max(self.per_filing,self.max_calls)>8) or
                not 1<=self.rpm<=10 or not 512<=self.output<=4096 or not 1<=self.timeout<=300):
            raise ModelError("请求设置无效，请核对计划、调用上限及频率。")
        if self.key and (not isinstance(self.key, str) or not self.key.isascii() or
                         not self.key.isprintable() or ' ' in self.key or len(self.key) > 4096):
            raise ModelError("凭据格式错误。")

    @property
    def endpoint(self):
        base=self.url.rstrip("/")
        return base if base.endswith("/chat/completions") else base+"/chat/completions"

    def public(self):
        from hashlib import sha256
        return dict(model=self.model, endpoint_sha256=sha256(self.endpoint.encode()).hexdigest(),
                    rpm=self.rpm, max_calls=self.max_calls, output=self.output,
                    protocol="chat-json-action-v1",
                    temperature=None if self.profile and self.profile.provider == "openai" else 0,
                    max_calls_per_filing=self.per_filing,
                    max_wire_bytes=self.max_wire_bytes)


class Throttle:
    """One local rolling window shared by processes using this project copy."""
    def __init__(self,path,clock=time.time,sleep=time.sleep):
        self.path=Path(path)
        self.limits={}
        self.total_cap=8
        self.clock=clock
        self.sleep=sleep

    def remaining(self,slot):
        cap=self.limits.get(slot,4)
        if not self.path.exists():
            return cap
        with sqlite3.connect(str(self.path)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='trial'").fetchone():
                return cap
            used,total=db.execute("SELECT sum(slot=?),count(*) FROM trial",(slot,)).fetchone()
            return max(0,min(cap-(used or 0),self.total_cap-total))

    def reserve(self,rpm,estimate,slot):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        if estimate>300000:
            raise ModelError("单次请求超过分钟预算。")
        db=sqlite3.connect(str(self.path),timeout=10)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS events(t REAL, reservation INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS trial(slot TEXT, t REAL)")
            while True:
                db.execute("BEGIN IMMEDIATE")
                used,total=db.execute("SELECT sum(slot=?),count(*) FROM trial",(slot,)).fetchone()
                if (used or 0)>=self.limits.get(slot,4) or total>=self.total_cap:
                    raise ModelError("本机试跑预算已耗尽，已阻止额外请求。")
                now=self.clock()
                db.execute("DELETE FROM events WHERE t<=?",(now-60.05,))
                rows=db.execute("SELECT t,reservation FROM events ORDER BY t").fetchall()
                wait=0
                if rows:
                    wait=max(0,rows[-1][0]+60/rpm+0.1-now)
                    if len(rows)>=rpm or sum(n for t,n in rows)+estimate>300000:
                        wait=max(wait,rows[0][0]+60.1-now)
                if wait<=0:
                    db.execute("INSERT INTO trial VALUES(?,?)",(slot,now))
                    db.execute("INSERT INTO events VALUES(?,?)",(now,estimate))
                db.commit()
                if wait<=0:
                    return
                self.sleep(wait)
        finally:
            db.close()


class RemoteFailure(ModelError):
    def __init__(self,reason,temporary=False,delay=0):
        super().__init__(reason)
        self.temporary=temporary
        self.delay=delay


def completion_body(settings, messages, limit):
    data = dict(model=settings.model, messages=messages, stream=False)
    if settings.profile and settings.profile.provider == "openai":
        data["max_completion_tokens"] = limit
    else:
        data.update(temperature=0, max_tokens=limit)
        if settings.profile and settings.profile.provider == "deepseek":
            data["thinking"] = {"type": "disabled"}
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def send(settings,body):
    """Standard TLS certificate checks. No redirects, raw response logging or fallback."""
    if not settings.key:
        raise ModelError("尚未设置本地 API Key。")
    endpoint=urlsplit(settings.endpoint)
    providers.require_active(settings.profile)
    options = dict(timeout=settings.timeout)
    if endpoint.port:
        options["port"] = endpoint.port
    conn=http.client.HTTPSConnection(endpoint.hostname,**options)
    if settings.profile and settings.profile.provider == "custom":
        conn._create_connection = providers.public_connection
    try:
        conn.request("POST",endpoint.path,body,{"Authorization":"Bearer "+settings.key,
                                               "Content-Type":"application/json"})
        resp=conn.getresponse()
        if resp.status!=200:
            delay=resp.getheader("Retry-After","")
            seconds=int(delay) if delay.isdigit() and len(delay)<6 else 0
            raise RemoteFailure("HTTP "+str(resp.status),resp.status in (429,500,502,503,504),
                                seconds or (60 if resp.status==429 else 2))
        data=resp.read(2_000_001)
        if len(data)>2_000_000:
            raise ModelError("响应过长。")
        return json.loads(data)
    except (TimeoutError,ConnectionError):
        raise RemoteFailure("连接中断或超时，可能已计费。") from None
    except (OSError,ValueError,http.client.HTTPException):
        raise RemoteFailure("连接或响应格式异常，请检查平台地址与协议。") from None
    finally:
        conn.close()


class Session:
    def __init__(self,settings,storage,transport=send,sleep=None):
        self.settings=settings
        self.folder=Path(storage)
        self.mock=transport is not send
        self.resumed={}
        self.transport=transport
        self.throttle=Throttle(self.folder/"quota.sqlite3")
        self.sleep=sleep if sleep is not None else time.sleep
        self.attempts=0
        self.lock=Lock()

    def remaining(self,slot,log):
        left=self.settings.per_filing-len(log)
        if not getattr(self.throttle, "daily", False):
            left=min(left,self.settings.max_calls-self.attempts)
        return left if self.mock else min(left,self.throttle.remaining(slot))

    def turn(self,messages,log,slot):
        body=completion_body(self.settings, messages, self.settings.output)
        # A conservative local byte estimate, never reported as actual token usage.
        if len(body)>self.settings.max_wire_bytes:
            raise ModelError("请求体超过本地容量，停止本期，未截断正文或审稿依据。")
        estimate=len(body)+self.settings.output+512
        for retry in range(2):
            with self.lock:
                daily = getattr(self.throttle, "daily", False)
                if (not daily and self.attempts>=self.settings.max_calls) or len(log)>=self.settings.per_filing:
                    raise ModelError("请求次数已用完，停止本轮。")
                if not self.mock:
                    if not self.settings.key:
                        raise ModelError("需要本机输入模型密钥。")
                    providers.require_active(self.settings.profile)
                    if not daily:
                        raise ModelError("尚未绑定每日额度。")
                    self.throttle.reserve(self.settings.rpm,estimate,slot)
                self.attempts+=1
                entry=dict(attempt=self.attempts,reserved_estimate=estimate,tokens=None)
                log.append(entry)
            start=time.monotonic()
            try:
                reply=self.transport(self.settings,body)
                if not isinstance(reply,dict):
                    raise ModelError("返回结构错误。")
                usage=reply.get("usage") or {}
                if isinstance(usage,dict):
                    for key in ("total_tokens","prompt_tokens","completion_tokens"):
                        val=usage.get(key)
                        if type(val) is int and val>=0:
                            entry["tokens" if key=="total_tokens" else key]=val
                try:
                    choice=reply["choices"][0]
                    text=choice["message"]["content"]
                except (KeyError,IndexError,TypeError):
                    raise ModelError("未收到兼容的聊天完成响应。") from None
                if not isinstance(text,str) or not text.strip() or choice.get("finish_reason")=="length":
                    raise ModelError("模型输出为空或被截断。")
                if self.settings.key and self.settings.key in text:
                    raise ModelError("响应包含敏感内容，已丢弃。")
                entry["status"]="received"
                return text.strip()
            except RemoteFailure as exc:
                entry["status"]=str(exc)
                if (retry or not exc.temporary or exc.delay>90 or
                        self.remaining(slot,log)<=getattr(self,"reserve_for_later",0)):
                    raise
                self.sleep(max(1,exc.delay))
            finally:
                entry["ms"]=round((time.monotonic()-start)*1000)
                entry.setdefault("status","failed")
