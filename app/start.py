"""Single-user local application. Only the eight public assets are served."""
from argparse import ArgumentParser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from threading import RLock
from urllib.parse import parse_qs
import webbrowser

import providers
from eventscope.backend import Backend
from monitor import Monitor, classify
from user.offline_sec import CachedTools
from user.secdesk.files import save

WEB = Path(__file__).resolve().parent / "frontend" / "web"
STATIC = ("index.html", "app.js", "desk.js", "desk.css", "base.css", "reader.js", "pricing.js", "icons.js")
PAID = {"chat", "confirm", "research", "question", "compare", "attach", "resume", "annotate", "retry_inquiry"}
OPTIONS = dict(provider="deepseek", model="deepseek-flash", base_url="", limit=100, action_limit=20,
               source="history", mode="fixture", contact="")


def check(test, message):
    if not test:
        raise ValueError(message)


class Workspace:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(exist_ok=True, parents=True, mode=0o700)
        self.file = self.root / "settings.json"
        # Mutations and model actions share a single writer. The read lock only
        # protects the active workspace and the last committed summary.
        self.lock = RLock()
        self._reads = RLock()
        self._snapshot = None
        self.cache = CachedTools()
        self.dates = sorted({r["filing_date"] for r in self.cache.samples()})
        self.key = ""
        self.host = self.watch = None
        options = dict(OPTIONS)
        if self.file.is_file():
            saved = json.loads(self.file.read_text(encoding="utf8"))
            options.update({k:saved[k] for k in OPTIONS if k in saved})
            if options["source"] == "sec":
                options["mode"] = "browse"  # Startup never authorizes model use.
        self.settings = options
        self.change(options)

    def public(self):
        return dict(self.settings, has_key=bool(self.key), revision=self.revision,
                    processing=self._snapshot is not None, **providers.usage())

    def change(self, data):
        check(data.keys() <= OPTIONS.keys() | {"key", "clear_key"}, "设置包含未知选项。")
        opt = {k:data.get(k,v) for k,v in self.settings.items()}
        contact = opt["contact"]
        check(isinstance(contact, str) and (not contact or len(contact)<=254 and
              contact.isascii() and re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[a-zA-Z]{2,}",contact)
              and contact.isprintable()), "请填写真实的 SEC 联系邮箱。")
        online = opt["source"] == "sec"
        check((online and opt["mode"] in ("browse", "live") and contact)
              or (opt["source"] == "history" and opt["mode"] == "fixture"),
              "在线模式需提供 SEC 联系邮箱。离线模式只允许示例。")
        check(all(type(opt[k]) is int and 1 <= opt[k] <= 100000 for k in ("limit", "action_limit")),
              "请输入 1 到 100000 的整数调用上限。")
        key = data.get("key","")
        check(isinstance(key,str) and (not key or key.isascii() and key.isprintable()
              and " " not in key and len(key) <= 4096), "无效的密钥格式。")
        active = opt["mode"] == "live"
        if not active or data.get("clear_key"):
            key = ""
        old_profile = providers.current()
        old_agent = os.environ.get("SEC_USER_AGENT","")
        host = watch = None
        try:
            opt.update(providers.configure(opt["provider"], opt["model"], opt["base_url"], opt["action_limit"]))
            same = all(opt[k] == self.settings[k] for k in ("model","provider","base_url"))
            if active and not key and same and not data.get("clear_key"):
                key = self.key
            check(not active or key, "请为当前服务单独输入密钥。更换模型后需重新填写。")
            if key:
                check(not any(key in str(v) for v in opt.values()), "密钥不可与其他设置混用。")
            providers.set_budget(self.root, opt["limit"])
            if online:
                os.environ["SEC_USER_AGENT"] = "EventScope Local " + contact
                os.environ["EVENTSCOPE_SEC_CACHE"] = str(self.root / "sec_cache")
            host = Backend(self.root, source=opt["source"], mode=opt["mode"], key=key or None,
                           limit=opt["limit"] if active else 0, tools=None if online else self.cache)
            watch = Monitor(self.root, source=opt["source"], tools=None if online else self.cache,
                            clock=None if online else lambda: host._as_of)
            if online:
                host._live.monitor_lookup = watch.lookup
            save(self.file, opt)
        except Exception:
            if watch:
                watch.close()
            if host:
                host.close()
            providers._profile = old_profile
            if old_profile:
                providers.set_budget(self.root, self.settings["limit"])
            os.environ["SEC_USER_AGENT"] = old_agent
            raise
        self.close()
        self.settings, self.key = opt, key
        self.host, self.watch = host, watch
        self.revision = secrets.token_hex(12)
        self.watch.start()
        return self.public()

    def close(self):
        with self.lock, self._reads:
            if self.watch:
                self.watch.close()
            if self.host:
                self.host.close()
            self.key = ""

    def _read(self, path):
        with self._reads:
            if path == "/api/settings":
                return self.public()
            if path == "/state":
                view = self.host.view() if self._snapshot is None else self._snapshot
                return dict(view, revision=self.revision, destination=self.settings["base_url"],
                            model=self.settings["model"], processing=self._snapshot is not None,
                            can_advance=self.host.source=="history" and view["as_of"][:10]<self.dates[-1],
                            **providers.usage())
            raw = path.partition("?")[2]
            query = parse_qs(raw, keep_blank_values=True, strict_parsing=True,
                             max_num_fields=2) if raw else {}
            check(set(query) <= {"page","label"} and all(len(v)==1 for v in query.values()),
                  "请检查公告页码和筛选条件。")
            page = query.get("page",["1"])[0]
            check(re.fullmatch(r"[1-9][0-9]{0,8}",page), "请填写有效页码。")
            return self.watch.state(page=int(page), label=query.get("label",[""])[0])

    @contextmanager
    def _processing(self):
        # The research host itself holds a transaction across model requests.
        # Readers must never enter it mid-write. Usage comes from a separate ledger.
        with self._reads:
            self._snapshot = self.host.view()
        try:
            yield
        finally:
            with self._reads:
                self._snapshot = None

    def handle(self, path, data=None, approved=False, revision=None):
        if data is None and (path in ("/state", "/api/settings", "/api/monitor")
                             or path.startswith("/api/monitor?")):
            return self._read(path)
        # Never queue a second approval or silently run an old edit when the first finishes.
        if not self.lock.acquire(blocking=False):
            raise ValueError("另一项操作正在处理，本次未执行。可先查看公司监控，稍后刷新再试。")
        try:
            if data is not None:
                check(isinstance(data,dict), "请使用 JSON 对象。")
                check(revision == self.revision, "配置已在其他页面更新，请刷新后重新确认。")
            if path=="/api/settings":
                with self._reads:
                    return self.change(data)
            if path=="/api/monitor":
                return self.watch.action(data)
            if path=="/api/clock" and data is not None:
                check(self.host.source=="history", "在线工作区不支持演示时钟。")
                # Check the date the user saw before computing the next disclosure.
                current = self.host.view()["as_of"]
                check(data.get("expected_as_of")==current,
                      f"资料时点已变更或缺失，当前为 {current[:10]}。本次未推进，请刷新后核对。")
                if set(data)=={"expected_as_of","next"} and data["next"] is True:
                    day = current[:10]
                    date = next((d for d in self.dates if d>day),None)
                    check(date,"已经是最后一个披露日。")
                else:
                    check(set(data)=={"expected_as_of","as_of"}, "请选择一个披露日期。")
                    date = data.get("as_of")
                    check(isinstance(date,str) and self.dates[0] <= date <= self.dates[-1] and len(date)==10,
                          "请选择演示区间内的日期。")
                self.host.advance(date)
                return self.handle("/state")
            if path.startswith("/api/prices?") and data is None:
                return self.host.request(path)
            if path=="/api/probe" and data is not None:
                if not approved or self.host.mode!="live":
                    raise PermissionError
                with self._processing():
                    return providers.probe(self.key)
            if path!="/api/user-agent/v1" or data is None:
                raise LookupError
            op = data.get("action")
            check(isinstance(op,str) and op not in ("process","study"), "无效操作。")
            if self.host.mode=="live" and op in PAID and not (
                    op=="confirm" and self.host.local_confirmation(data.get("proposal_id"))):
                if not approved:
                    raise PermissionError
                with self._processing(), providers.action():
                    result = self.host.submit(data)
            else:
                # No billing context at all for catalog reads, local actions or monitoring.
                with self._processing():
                    result = self.host.submit(data)
            if result.get("screen")=="filings":
                for row in result.get("result",{}).get("data",{}).get("items",[]):
                    row.update(classify(row))
            return result
        finally:
            self.lock.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data, mime="application/json"):
        raw = data if isinstance(data,bytes) else json.dumps(
            data, ensure_ascii=False, allow_nan=False, separators=(",",":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (ConnectionError, TimeoutError):
            pass

    def handle_request(self, post):
        host = "127.0.0.1:"+str(self.server.server_port)
        origin = self.headers.get("Origin")
        if (self.headers.get("Host")!=host or (post or origin) and origin!="http://"+host or
                self.headers.get("Sec-Fetch-Site","none") not in ("none","same-origin")):
            return self.reply(403,dict(ok=False,message="仅支持本机同源访问。"))
        name = "index.html" if self.path=="/" else self.path[1:]
        if not post and name in STATIC:
            mime = {"js":"text/javascript","html":"text/html","css":"text/css"}[name.split(".")[-1]]
            return self.reply(200,(WEB/name).read_bytes(),mime)
        if (self.headers.get("X-EventScope")!="desk" or
                not secrets.compare_digest(self.headers.get("X-Session","").encode(),self.server.token.encode())):
            return self.reply(403,dict(ok=False,message="会话已失效。请重新打开启动窗口中显示的完整本机链接。"))
        try:
            data = None
            if post:
                count = int(self.headers.get("Content-Length","0"))
                check(0<count<=65536 and self.headers.get_content_type()=="application/json","请求大小或格式异常。")
                data = json.loads(self.rfile.read(count))
            result = self.server.workspace.handle(self.path,data,
                       self.headers.get("X-EventScope-Confirm")=="yes",self.headers.get("X-Revision"))
        except PermissionError:
            return self.reply(403,dict(ok=False,message="请先确认本次模型调用。"))
        except (KeyError, IndexError, TypeError, OverflowError, RecursionError, json.JSONDecodeError):
            return self.reply(400,dict(ok=False,message="请检查提交的选项。"))
        except ValueError as e:
            return self.reply(400,dict(ok=False,message=str(e)[:260]))
        except LookupError:
            return self.reply(404,dict(ok=False,message="未找到对应接口。"))
        except Exception:
            return self.reply(500,dict(ok=False,message="操作中断，请检查资料和已保存的研究记录。"))
        self.reply(200,result)

    def do_POST(self):
        self.handle_request(True)

    def do_GET(self):
        self.handle_request(False)


@contextmanager
def application(root,port=0):
    # A second process must not independently change the same workspace or model budget.
    root=Path(root).resolve()
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    lock=sqlite3.connect(root/"instance.sqlite3",timeout=0.5)
    try:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise ValueError("工作区正在运行，请使用原启动窗口的链接或指定另一数据目录。") from None
        with ThreadingHTTPServer(("127.0.0.1",port),Handler) as server:
            server.token=secrets.token_urlsafe()
            server.workspace=Workspace(root)
            try:
                yield server
            finally:
                with server.workspace.lock:
                    server.workspace.close()
    finally:
        lock.close()


def main():
    parser=ArgumentParser(description="EventScope · 本地公告投研工作台")
    parser.add_argument("--port",type=int,default=0,help="默认选择空闲的本地端口")
    parser.add_argument("--data-dir",type=Path,default=Path.home()/".eventscope",help="个人数据目录")
    parser.add_argument("--no-browser",action="store_true",help="只显示本机访问地址")
    args=parser.parse_args()
    if not 0<=args.port<=65535:
        parser.error("端口超出范围")
    os.umask(0o077)
    try:
        with application(args.data_dir,args.port) as server:
            url=f"http://127.0.0.1:{server.server_port}/#session={server.token}"
            print("EventScope 本机访问链接（仅本人使用，勿转发）\n"+url+"\n停止服务请按 Ctrl+C。",flush=True)
            if not args.no_browser:
                try:
                    webbrowser.open(url)
                except (OSError,webbrowser.Error):
                    pass
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, sqlite3.Error) as e:
        raise SystemExit(f"工作台未能启动，请检查端口和数据目录。{e}") from None
