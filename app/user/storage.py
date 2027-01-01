"""Local, private workspace per principal and replay. No model prompts in the public view."""

from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from threading import RLock
from uuid import uuid4

from common.bridge import digest, timestamp


class RequestError(ValueError):
    """Only use with messages suitable for the investor."""


def ensure(condition, message):
    if not condition:
        raise RequestError(message)


def uid():
    return uuid4().hex


def required(obj, field):
    value = obj.get(field)
    ensure(isinstance(value, str) and value.strip(), "请提供有效的 " + field)
    return value.strip()


def workspace(user, context, replay):
    ensure(isinstance(user, str) and user.strip(), "请先登录。")
    ensure(isinstance(replay, str) and replay.strip(), "请选择工作区。")
    return digest([user, context["mode"], context["catalog"], replay])


def initial():
    return dict(events={}, records={}, links={}, proposals={}, revision=0, receipts={})


class LocalStore:
    """One local service owns the store. No database transaction waits for a model reply."""

    def __init__(self, path=":memory:", *, session_cache=None):
        if str(path) != ":memory:":
            path = Path(path)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.touch(mode=0o600, exist_ok=True)
        self._lock = RLock()
        self._owners = {}
        self._sessions = session_cache
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self._db.execute("CREATE TABLE IF NOT EXISTS workspace (id TEXT PRIMARY KEY, data TEXT)")

    @staticmethod
    def _detach_session(state):
        """Only desktop sessions use this overlay. Keep previews and temporary preferences off disk."""
        preferences = state.get("memory", {}).get("preferences", {})
        scoped = {k: preferences.pop(k) for k in list(preferences) if k.startswith("session:")}
        proposals, state["proposals"] = state.get("proposals", {}), {}
        return dict(proposals=proposals, preferences=scoped)

    @contextmanager
    def edit(self, key, now):
        with self._lock:
            owner = self._owners.setdefault(key, RLock())
        with owner:
            with self._lock:
                record = self._db.execute("SELECT data FROM workspace WHERE id=?", (key,)).fetchone()
            state = json.loads(record[0]) if record else initial()
            ensure(
                not state.get("clock") or timestamp(now) >= timestamp(state["clock"]),
                "当前工作区已有更晚的记录。回到较早时点请新建回放工作区。",
            )
            state["clock"] = now
            if self._sessions is not None:
                # Ignore session:desk and unconfirmed previews left by earlier versions.
                self._detach_session(state)
                current = deepcopy(self._sessions.get(key, {}))
                state["proposals"] = current.get("proposals", {})
                if current.get("preferences"):
                    state.setdefault("memory", {}).setdefault("preferences", {}).update(current["preferences"])
            yield state
            if self._sessions is not None:
                updated = self._detach_session(state)
            encoded = json.dumps(state, ensure_ascii=False, allow_nan=False)
            if not record or record[0] != encoded:
                with self._lock, self._db:
                    if record is None:
                        edit = self._db.execute("INSERT OR IGNORE INTO workspace VALUES(?,?)", (key, encoded))
                    else:
                        edit = self._db.execute(
                            "UPDATE workspace SET data=? WHERE id=? AND data=?", (encoded, key, record[0])
                        )
                    ensure(edit.rowcount == 1, "该工作区已由另一进程更新，请先刷新。")
            if self._sessions is not None:
                self._sessions[key] = updated

    def close(self):
        with self._lock:
            self._db.close()
