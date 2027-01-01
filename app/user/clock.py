"""Server-side clocks for authenticated 工作台 hosts. No model or network calls.

The host chooses the catalogue, authorised disclosure times and release version.
Use session() for each request and pass that DeskSession to WorkbenchPort. Only the
host, after checking presenter privileges, may call advance() or restart().
Never construct a DeskSession from the browser. A teacher observes an already
started replay under the authorised owner's id, with presentation=True.
"""

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sqlite3
from threading import RLock
from zoneinfo import ZoneInfo

from common.bridge import digest, timestamp
from .gateway import DeskSession
from .storage import RequestError, ensure, uid

_ET = ZoneInfo("America/New_York")
_STALE = "回放已切换或时间已推进，请刷新当前工作区。"


def _context(mode, catalog, as_of):
    return dict(contract="sec_tools.v1", mode=mode, catalog=catalog, as_of=as_of)


def _identity(user_id, session_id):
    ensure(all(isinstance(v, str) and v.strip() for v in (user_id, session_id)), "请先登录。")


def live_session(user_id, session_id, *, catalog="sec-live", display_name="",
                 key_configured=False, presentation=False, version=""):
    """Use the host clock and a stable workspace, including across trading days."""
    _identity(user_id, session_id)
    ensure(isinstance(catalog, str) and catalog.strip(), "请选择实时资料目录。")
    context = _context("live", catalog, datetime.now(_ET).isoformat())
    return DeskSession(user_id, session_id, context, replay=digest(["live", version]),
                       display_name=display_name, key_configured=key_configured,
                       presentation=presentation)


class ReplayClock:
    """One active run per user, source, schedule and version.

    The database contains only an opaque scope, run id and current position.
    Restart creates an isolated run without mutating the older research store.
    Files disclosed simultaneously become visible together.
    """

    def __init__(self, path, *, catalog, times, mode="offline", version=""):
        ensure(mode in ("offline", "fixture"), "回放需要冻结目录或离线演练目录。")
        ensure(isinstance(catalog, str) and catalog.strip(), "请选择回放资料目录。")
        try:
            by_instant = {}
            for value in times:
                by_instant.setdefault(timestamp(value), value)
            self._times = tuple(by_instant[t] for t in sorted(by_instant))
        except (ValueError, AttributeError, TypeError, OverflowError):
            raise RequestError("请在服务端配置含时区的资料放行时点。") from None
        ensure(self._times, "该目录还没有可回放的资料。")
        self._mode, self._catalog = mode, catalog
        self._scope = digest([mode, catalog, version, self._times])
        self._lock = RLock()
        if str(path) != ":memory:":
            path = Path(path)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.touch(mode=0o600, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS backend_replay_clock "
            "(owner TEXT PRIMARY KEY, replay TEXT NOT NULL, position INTEGER NOT NULL)"
        )

    def _context(self, position):
        return _context(self._mode, self._catalog, self._times[position])

    def _read(self, user_id):
        owner = digest([self._scope, user_id])
        row = self._db.execute(
            "SELECT replay,position FROM backend_replay_clock WHERE owner=?", (owner,)
        ).fetchone()
        return owner, row

    def session(self, user_id, session_id, *, display_name="", key_configured=False,
                presentation=False):
        """Create on the first user visit, or resume the same account's active run."""
        _identity(user_id, session_id)
        with self._lock, self._db:
            owner, row = self._read(user_id)
            if row is None:
                ensure(not presentation, "当前尚无获准展示的回放。")
                self._db.execute(
                    "INSERT OR IGNORE INTO backend_replay_clock VALUES(?,?,0)", (owner, uid())
                )
                _, row = self._read(user_id)
            replay, position = row
            return DeskSession(user_id, session_id, self._context(position), replay=replay,
                               display_name=display_name, key_configured=key_configured,
                               presentation=presentation)

    def _current(self, desk):
        ensure(isinstance(desk, DeskSession), "请使用已登录的回放会话。")
        _identity(desk.user_id, desk.session_id)
        owner, row = self._read(desk.user_id)
        ensure(row and row[0] == desk.replay and self._context(row[1]) == desk.context, _STALE)
        return owner, row[1]

    def status(self, desk):
        """Public availability flag. Never include the schedule, next date or total."""
        with self._lock:
            _, position = self._current(desk)
            return {"can_advance": not desk.presentation and position + 1 < len(self._times)}

    def advance(self, desk, *, expected_as_of):
        """Move one step from the displayed cutoff, never to a requested future time."""
        return self._move(desk, restart=False, expected_as_of=expected_as_of)

    def restart(self, desk):
        return self._move(desk, restart=True, expected_as_of=None)

    def _move(self, desk, *, restart, expected_as_of):
        with self._lock, self._db:
            owner, index = self._current(desk)
            ensure(not desk.presentation, "教师展示仅可查看已放行的记录。")
            if not restart:
                ensure(expected_as_of == self._times[index], _STALE)
                ensure(index + 1 < len(self._times), "已到当前获准回放的最后时点。")
            position, replay = (0, uid()) if restart else (index + 1, desk.replay)
            # Compare and swap protects against two workers processing the same click.
            result = self._db.execute(
                "UPDATE backend_replay_clock SET replay=?,position=? "
                "WHERE owner=? AND replay=? AND position=?",
                (replay, position, owner, desk.replay, index),
            )
            ensure(result.rowcount == 1, _STALE)
            return replace(desk, replay=replay, context=self._context(position))

    def close(self):
        with self._lock:
            self._db.close()
