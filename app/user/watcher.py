"""工作台 后端的可选轮询器，导入和构造时均不启动。

    watcher = TrackingWatcher(authorized_sessions, agent_for_session, interval_seconds=900)
    watcher.run_once()  # 或由后端唯一的调度进程在启动和关闭时调用 start() / stop()
    watcher.status()    # 仅供服务端运维查看。用户的新增项仍从 tracking 读取。

authorized_sessions() 每轮重新提供有权限的 DeskSession，实盘使用最新服务端
as_of，回放由主持人控制时钟。agent_for_session 与 WorkbenchPort 共用同一存储。
只检查目录，不读附件、不调用模型。数据集 可按公开请求及时间缓存目录，
个人事件、候选和检查点由各自工作区管理。
"""

from copy import deepcopy
from datetime import datetime, timezone
import math
import threading

from common.bridge import timestamp

from .gateway import DeskSession
from .storage import workspace


def _counts(status):
    return dict(status=status, checked=0, completed=0, added=0, partial=0, failed=0, finished_at=None)


class TrackingWatcher:
    """单实例防重入。added 按各事件新增候选计数，failed 包括会话或事件故障。"""

    def __init__(self, sessions, agent_for_session, *, interval_seconds=900):
        if not math.isfinite(interval_seconds) or not 0 < interval_seconds <= threading.TIMEOUT_MAX:
            raise ValueError("请提供有效的轮询间隔（秒）。")
        self._sessions = sessions
        self._agent = agent_for_session
        self._interval = interval_seconds
        self._poll = threading.Lock()
        self._state = threading.Lock()
        self._stop = threading.Event()
        self._worker = None
        self._last = _counts("idle")

    def status(self):
        with self._state:
            running = self._worker is not None and self._worker.is_alive()
            return dict(self._last, running=running, busy=self._poll.locked())

    def start(self):
        """立即检查一次，之后在每轮完成后间隔指定秒数。重复启动返回 False。"""
        with self._state:
            if self._worker is not None and self._worker.is_alive():
                return False
            self._stop.clear()
            self._worker = threading.Thread(target=self._loop, name="events-check")
            self._worker.start()
            return True

    def stop(self):
        """唤醒等待中的轮询线程，等待正在处理的事件返回。"""
        with self._state:
            self._stop.set()
            worker = self._worker
        if worker and worker is not threading.current_thread():
            worker.join()

    def _loop(self):
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self._interval)

    def _stopping(self):
        return self._worker is threading.current_thread() and self._stop.is_set()

    def _active_sessions(self, counts):
        latest = {}
        try:
            for desk in self._sessions():
                try:
                    if not isinstance(desk, DeskSession) or not desk.session_id:
                        raise ValueError
                    if desk.presentation:
                        continue
                    key = workspace(desk.user_id, desk.context, desk.replay)
                    when = timestamp(desk.context["as_of"])
                    if key not in latest or when > latest[key][0]:
                        latest[key] = (when, desk)
                except Exception:
                    counts["failed"] += 1
        except Exception:
            counts["failed"] += 1
        return (desk for _, desk in latest.values())

    def _check(self, desk, counts):
        agent = self._agent(desk)

        def call(**request):
            response = agent.handle(
                desk.user_id,
                request,
                context=deepcopy(desk.context),
                session_id=desk.session_id,
                replay=desk.replay,
            )
            if not response["ok"]:
                raise ValueError
            return response

        seen = set()
        for card in call(action="tracking", filter="active")["items"]:
            if self._stopping():
                break
            try:
                key = card["event_id"]
                if key in seen or not card["tracking"] or card["ended"]:
                    continue
                seen.add(key)
                counts["checked"] += 1
                result = call(action="sync", event_id=key)
                # 后续页失败时，前面页的候选可能已经写入工作区。
                counts["added"] += len(result["added"])
                scan = result["updates"]
                if scan["status"] not in {"ok", "empty", "partial"}:
                    raise ValueError
                if scan["status"] == "partial" or scan["coverage"].get("gaps") or scan.get("next_cursor"):
                    counts["partial"] += 1
                counts["completed"] += 1
            except Exception:
                # 模型、工具和后端异常可能包含私人内容。只汇总次数，不记录原文。
                counts["failed"] += 1

    def run_once(self):
        """供 工作台 已有调度器直接调用。并发触发返回 busy，保留上轮完整状态。"""
        if not self._poll.acquire(blocking=False):
            return _counts("busy")
        try:
            counts = _counts("ok")
            for desk in self._active_sessions(counts):
                if self._stopping():
                    break
                try:
                    self._check(desk, counts)
                except Exception:
                    counts["failed"] += 1
            if self._stopping():
                counts["status"] = "stopped"
            elif counts["failed"] or counts["partial"]:
                counts["status"] = "partial" if counts["completed"] or counts["added"] else "error"
            counts["finished_at"] = datetime.now(timezone.utc).isoformat()
            with self._state:
                self._last = counts.copy()
            return counts
        finally:
            self._poll.release()
