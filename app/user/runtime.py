"""研究后端 product wiring for an authenticated 工作台 host. No network or key lookup on construction."""

from copy import deepcopy
from functools import partial
from pathlib import Path
from threading import RLock

from common.bridge import digest, timestamp
from research.learning.library import Library
from research.unified import manifest

from .agent import UserInteractionAgent
from .clock import ReplayClock, live_session
from .gateway import DeskSession, WorkbenchPort
from .plans import ReleasePlanFactory
from .recording import Recordings, RecordedInteraction, RecordedResearch
from .research import ResearchBridge, demo_bridge
from .sec import SecGateway
from .storage import LocalStore, ensure, RequestError


def installed_tools(name, arguments, *, context):
    """Use the 数据集 v1.3 package only when the host has installed it. No other provider fallback."""
    try:
        from filing_tools.sec_tools import call_tool
    except ImportError:
        raise RequestError("数据集 公告工具尚未安装，请先连接对应目录。") from None
    return call_tool(name, arguments, context=context)


class Workbench(WorkbenchPort):
    """Construct once per deployment. 工作台 obtains a fresh session after authentication.

    services are callbacks provided by the host. interaction(desk) returns a completion
    function; authorize(desk, plan) and authorize_question(desk, plan, *, question)
    return an engine for the exact authorized slot, or None to decline.
    """

    paths = WorkbenchPort.paths | {"/api/user-agent/v1/replay"}

    def _route(self, environ, request):
        if environ["PATH_INFO"] != "/api/user-agent/v1/replay":
            return super()._route(environ, request)
        try:
            ensure(isinstance(request, dict) and set(request) <= {"action", "ticket"},
                   "请使用回放控件，资料时点和权限由宿主提供。")
            return self.control(environ["eventscope.session"], request.get("action", "status"),
                                ticket=request.get("ticket"),
                                presenter=environ.get("eventscope.presenter") is True)
        except RequestError as exc:
            return dict(ok=False, screen="notice", message=str(exc))

    def __init__(self, directory, *, mode, catalog, times=(), tools=installed_tools,
                 release=None, config=None, study=None, interaction=None,
                 authorize=None, authorize_question=None, recording=None,
                 playback=False, public_report_allowed=None, fixture_version="1", library_path=None):
        ensure(mode in ("live", "demo", "fixture"), "请选择实时、正式回放或模拟演练。")
        ensure(bool(catalog) and (mode != "live" or catalog == "sec-live"),
               "请提供 数据集 对应的资料目录。")
        ensure(not playback or (recording and mode != "live"), "按存档播放需要固定目录和录制批次。")
        ensure(not recording or (isinstance(recording, str) and recording.strip() and mode != "live"),
               "录制批次只适用于冻结目录。")
        ensure(not playback or not any((interaction, authorize, authorize_question)),
               "只读模型回放不能接入新的模型或授权。")
        self.mode, self.catalog = mode, catalog
        self.directory = Path(directory).resolve()
        self.study = deepcopy(study)
        self._public = public_report_allowed
        self._interaction = interaction
        self._grant, self._grant_question = authorize, authorize_question
        self._recording, self.playback = recording, playback
        self._locks, self._mutex = {}, RLock()
        self._library = None
        if mode == "fixture":
            ensure(release is None and not authorize and not authorize_question,
                   "模拟研究不接受正式研究授权或真实发布版本。")
            self._plan = None
            self.version = "fixture-" + fixture_version
            self.release_hash = None
            split = "dev"
        else:
            self._plan = ReleasePlanFactory(mode=mode, release=release, config=config,
                                            directory=self.directory / "model")
            self.release_hash = self._plan.release_hash
            self.version = self.release_hash or "live-dev-" + digest(manifest(self._plan.config))
            split = self._plan.split
            if library_path is not None and not playback:
                self._library = Library.local(Path(library_path))
        self.split = split
        self.gateway = SecGateway(tools, split=split)
        isolation = digest([mode, self.version, recording, playback])
        self._scope = isolation
        self.store = LocalStore(self.directory / "desk.sqlite3")
        self.clock = None
        self._vault = None
        try:
            if mode != "live":
                self.clock = ReplayClock(self.directory / "clock.sqlite3", catalog=catalog,
                                         times=times, mode="offline", version=isolation)
            if recording:
                self._vault = Recordings(self.directory / "recordings.sqlite3")
        except Exception:
            self.close()
            raise
        super().__init__(self._agent)

    def close(self):
        for item in (self.store, self.clock, self._vault):
            if item is not None:
                item.close()

    def session(self, user_id, session_id, **options):
        if self.clock:
            return self.clock.session(user_id, session_id, **options)
        return live_session(user_id, session_id, catalog=self.catalog, version=self._scope, **options)

    def _lock(self, desk):
        with self._mutex:
            return self._locks.setdefault(desk.user_id, RLock())

    def _check(self, desk):
        ensure(isinstance(desk, DeskSession), "请由宿主提供登录会话。")
        if self.clock:
            return self.clock.status(desk)
        current = self.session(desk.user_id, desk.session_id)
        ensure(desk.replay == current.replay and desk.context["mode"] == "live"
               and desk.context["catalog"] == self.catalog
               and timestamp(desk.context["as_of"]) <= timestamp(current.context["as_of"]),
               "实时来源或时间不一致，请重新打开。")
        return dict(can_advance=False)

    def _bridge(self, desk):
        if self.mode == "fixture":
            return demo_bridge()
        # Bind both grants to this principal. Credentials never pass through an 工作台 body.
        factory = self._plan.bind(
            partial(self._grant, desk) if self._grant else None,
            partial(self._grant_question, desk) if self._grant_question else None,
            directory=self.directory / "model" / digest([desk.user_id, desk.replay]),
        )
        return ResearchBridge(engine_factory=factory, policy=factory.policy, version=self.version,
                              library=self._library)

    def _agent(self, desk):
        self._check(desk)
        complete = None
        if self._interaction and not desk.presentation:
            try:
                complete = self._interaction(desk)
            except Exception:
                # A missing account key or an unavailable language service
                # must not block the directory, manual actions or saved work.
                complete = None
        research = None
        if not desk.presentation:
            if not self.playback and (self.mode == "fixture" or self._grant or self._grant_question):
                research = self._bridge(desk)
            if self._vault:
                ns = digest([desk.user_id, self.version, self.catalog, self._recording])
                now = desk.context["as_of"]
                if self.playback or research is not None:
                    research = RecordedResearch(self._vault, ns, now, self.version, writer=research)
                if self.playback or complete is not None:
                    complete = RecordedInteraction(self._vault, ns, now, writer=complete)
        return UserInteractionAgent(self.gateway, store=self.store, research=research,
                                    complete=complete, study=self.study)

    @staticmethod
    def _ticket(desk):
        return digest([desk.replay, desk.context["as_of"]])

    def control(self, desk, command="status", *, ticket=None, presenter=False):
        """Host-only. presenter comes from server permissions, never from JSON."""
        with self._lock(desk):
            status = self._check(desk)
            if command != "status":
                ensure(self.clock and presenter and not desk.presentation, "当前会话不能控制回放。")
                ensure(ticket == self._ticket(desk), "回放位置已变化，请刷新后重试。")
                if command == "advance":
                    desk = self.clock.advance(desk, expected_as_of=desk.context["as_of"])
                elif command == "restart":
                    desk = self.clock.restart(desk)
                else:
                    raise RequestError("未知的回放操作。")
                status = self.clock.status(desk)
            return dict(ok=True, screen="clock", as_of=desk.context["as_of"], mode=desk.context["mode"],
                        playback=self.playback, ticket=self._ticket(desk),
                        can_advance=bool(presenter and status["can_advance"]))

    def dispatch(self, session, request):
        if not isinstance(session, DeskSession) or not isinstance(request, dict):
            return dict(ok=False, screen="notice", message="请先登录并选择操作。")
        try:
            with self._lock(session):
                self._check(session)
                if session.presentation and request.get("action") == "process":
                    rid = request.get("report_id")
                    ensure(isinstance(rid, str) and self._public and self._public(session, rid),
                           "请先选择获准展示的当期报告。")
                result = super().dispatch(session, request)
                if result.get("ok"):
                    result["runtime"] = dict(mode=self.mode, split=self.split, playback=self.playback,
                                             selected=self._plan.policy["id"] if self._plan else None,
                                             release_hash=self.release_hash)
                return result
        except RequestError as exc:
            return dict(ok=False, screen="notice", message=str(exc))
