"""One private interactive workspace for 数据集's historical or live SEC sources."""

from datetime import date, datetime, time
from pathlib import Path
from threading import RLock
from zoneinfo import ZoneInfo

from common.bridge import read, require, timestamp
from user.agent import UserInteractionAgent
from user.clock import live_session
from user.gateway import DeskSession, WorkbenchPort
from user.offline_sec import CachedTools
from user.research import demo_bridge
from user.sec import SecGateway
from user.secdesk.audit import audit
from user.secdesk.files import save
from user.storage import LocalStore, uid, workspace
from user.timeline import event_card, record_card
from user.watcher import TrackingWatcher

from .service_models import clients, fixture_reply
from .service_sources import ArchiveGateway, LiveTools

_NY = ZoneInfo("America/New_York")


def _cutoff(value):
    require(isinstance(value, str) and value, "请提供美东日期或带时区的资料时点。")
    if len(value) == 10:
        return datetime.combine(date.fromisoformat(value), time(23, 59, 59), _NY).isoformat()
    return timestamp(value).astimezone(_NY).isoformat()


class _WorkspaceWatcher(TrackingWatcher):
    """Take the active clock after, not before, a concurrent user operation."""

    def __init__(self, service):
        super().__init__(lambda: [service._session()], lambda _: service.agent)
        self._workspace_lock = service.lock

    def run_once(self):
        with self._workspace_lock:
            return super().run_once()


class ResearchService:
    """The host selects source, folder and optional model before accepting requests.

    One instance owns one local investor workspace. All operations are synchronous.
    A new folder gives an independent session, clock, personal memory and budget.
    """

    def __init__(self, root, source="history", as_of=None, *, mode="browse", key=None, limit=0,
                 tools=None, complete=None, research=None, session_state=None):
        require(source in ("history", "sec"), "请选择 history 或 sec。")
        require(mode in ("browse", "fixture", "live"), "请选择 browse、fixture 或 live。")
        require(mode == "live" or (key is None and limit == 0), "仅 live 模式接受模型凭据与额度。")
        require(mode == "fixture" or (complete is None and research is None),
                "自定义模型或研究引擎仅允许离线联调，不能混用真实凭据。")
        require(source == "history" or as_of is None, "实时模式只使用当前服务器时间。")
        self.source, self.mode, self.limit = source, mode, limit
        self.folder = Path(root).expanduser().resolve() / "product" / source / ("live" if source=="sec" else mode)
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = RLock()
        self.closed = False
        self._clock_file = self.folder / "clock.json"
        self._live = None
        self.case_library = "not_loaded"
        self._count = lambda: 0
        if mode == "live":
            complete, research, self._count = clients(self.folder, source, key, limit)
            self.case_library = "ready" if research.library is not None else "missing"
        elif mode == "fixture":
            self.case_library = "fixture" if research is None else "injected"
            complete = fixture_reply if complete is None else complete
            research = demo_bridge() if research is None else research

        if source == "history":
            provider = CachedTools() if tools is None else tools
            self.catalog = getattr(provider, "catalog", "history-local")
            prior = read(self._clock_file) if self._clock_file.exists() else {}
            require(prior.get("catalog", self.catalog) == self.catalog,
                    "历史目录已变化，请使用新的工作区。")
            if as_of is None:
                as_of = prior.get("as_of")
                if as_of is None:
                    require(hasattr(provider, "samples"), "自定义历史目录需要提供起始时点。")
                    as_of = min((r["available_at"] for r in provider.samples()), key=timestamp)[:10]
            self._set_time(as_of, prior.get("as_of"))
            gateway = ArchiveGateway(provider)
        else:
            if tools is None:
                self._live = tools = LiveTools(self.folder)
            gateway = SecGateway(tools)
        # The desktop host keeps this small overlay across browser refreshes and
        # cache eviction. A new process starts with no preferences or proposals in it.
        session = {} if session_state is None else session_state
        self._session_id = session.setdefault("id", uid())
        self.store = LocalStore(self.folder/"workspace.sqlite3", session_cache=session.setdefault("cache", {}))
        self.agent = UserInteractionAgent(gateway, store=self.store, research=research, complete=complete)
        self.port = WorkbenchPort(lambda session: self.agent)
        self.watcher = _WorkspaceWatcher(self)

    def _set_time(self, value, prior):
        when = _cutoff(value)
        require(not prior or timestamp(when) >= timestamp(prior), "回到较早时点请新建工作区。")
        save(self._clock_file, dict(catalog=self.catalog, as_of=when))
        self._as_of = when

    def _session(self):
        require(not self.closed, "工作区已关闭。")
        if self.source == "sec":
            return live_session("local", self._session_id, version='live', key_configured=self.mode == "live")
        ctx = dict(contract="sec_tools.v1", mode="offline", catalog=self.catalog, as_of=self._as_of)
        return DeskSession("local", self._session_id, ctx, replay=self.mode, key_configured=self.mode == "live")

    def local_confirmation(self, proposal_id):
        """Consult only the server's own preview for this browser before waiving a model prompt."""
        with self.lock:
            desk = self._session()
            key = workspace(desk.user_id, desk.context, desk.replay)
            with self.store.edit(key, desk.context["as_of"]) as state:
                proposal = state["proposals"].get(desk.session_id)
                return bool(proposal and proposal["key"] == proposal_id
                            and proposal.get("requires_model") is False)

    def _meta(self, desk):
        return dict(source=self.source, mode=self.mode, data_mode=desk.context["mode"],
                    as_of=desk.context["as_of"], calls=self._count(), limit=self.limit,
                    simulated=self.mode=="fixture", case_library=self.case_library)

    def advance(self, as_of):
        """Move only the historical disclosure boundary. No fetch or model work."""
        with self.lock:
            require(not self.closed and self.source=="history", "仅历史工作区可手动推进。")
            self._set_time(as_of, self._as_of)
            return self.view()

    def view(self):
        with self.lock:
            desk = self._session()
            key = workspace(desk.user_id, desk.context, desk.replay)
            with self.store.edit(key, desk.context["as_of"]) as state:
                records = [record_card(r) for r in state["records"].values()]
                tracking = [event_card(e) for e in state["events"].values() if e["tracking"]]
            return dict(ok=True, screen="workspace", records=records, tracking=tracking,
                        account=self.port.dispatch(desk, {"action":"account"}), **self._meta(desk))

    def submit(self, request):
        """Dispatch existing 工作台 actions. A poll reads directories only."""
        with self.lock:
            desk = self._session()
            if isinstance(request, dict) and request.get("action") == "poll":
                result = self.watcher.run_once()
                status = result["status"]
                out = dict(ok=status in ("ok", "partial"), screen="poll", result=result)
                if status != "ok":
                    out["message"] = {
                        "partial": "部分目录未完整取得，已保留可用结果。请稍后再次检查更新。",
                        "error": "本次检查未能取得完整目录，原跟踪记录已保留。请稍后重试。",
                        "busy": "正在检查更新，请稍后刷新。",
                    }.get(status, "检查更新已中止，请稍后重试。")
            else:
                out = self.port.dispatch(desk, request)
            if out.get("screen") == "report" and out.get("record"):
                key = workspace(desk.user_id, desk.context, desk.replay)
                with self.store.edit(key, desk.context["as_of"]) as state:
                    record = state["records"][out["record"]["report_id"]]
                    try:
                        out["audit"] = audit(record["frame"])
                    except (ValueError, KeyError, AttributeError, TypeError):
                        out["audit"] = None
                        out.setdefault("warnings", []).append("部分协作详情暂不可用，原报告已保留。")
            return dict(out, runtime=self._meta(desk))

    def close(self):
        self.watcher.stop()
        with self.lock:
            if not self.closed:
                self.store.close()
                if self._live is not None:
                    self._live.close()
                self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
