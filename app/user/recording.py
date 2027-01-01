"""Immutable, owner-scoped receipts for a staged product replay.

The catalogue always supplies the currently visible materials first. This store
cannot list future filings or provide a fallback model. An alternate replay
may have different event/report IDs, so only the original filing identities,
content, approved version, prior research and question identify a recording.
"""

from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from threading import RLock

from common.bridge import digest, timestamp
from research.unified.journal import public_document

from .research import _filing_scope
from .storage import ensure


class Recordings:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS recordings "
                         "(id TEXT PRIMARY KEY, at TEXT, data TEXT, checksum TEXT)")
        self._lock = RLock()

    def close(self):
        with self._lock:
            self._db.close()

    def put(self, key, at, value):
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False)
        checksum = digest(value)
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO recordings VALUES(?,?,?,?)",
                             (key, at, payload, checksum))
            return self._db.execute("SELECT checksum FROM recordings WHERE id=?", (key,)).fetchone()[0] == checksum

    def get(self, key, now, *, optional=False):
        with self._lock:
            row = self._db.execute("SELECT at, data, checksum FROM recordings WHERE id=?", (key,)).fetchone()
        if row is None and optional:
            return None
        ensure(row and timestamp(row[0]) <= timestamp(now),
               "当前时点没有与所选原件、问题和研究版本匹配的记录。没有调用模型。")
        value = json.loads(row[1])
        ensure(digest(value) == row[2], "回放资料不完整，请检查原始记录。")
        return value


class RecordedResearch:
    def __init__(self, vault, namespace, now, version, writer=None):
        self.vault, self.namespace, self.now = vault, namespace, now
        self.version, self.writer = version, writer

    def run(self, documents, *, previous_frames, question=None):
        docs = list(documents)
        ensure(docs and all(timestamp(d["available_at"]) <= timestamp(self.now) for d in docs),
               "回放只允许使用当前已公开的材料。")
        scope = [(public_document(d), _filing_scope(d), d["split"], d.get("source_map")) for d in docs]
        key = digest([self.namespace, "research", scope,
                      [digest(frame["report"]) for frame in previous_frames], question])
        if self.writer is not None:
            frame = self.writer.run(docs, previous_frames=previous_frames, question=question)
            if frame["report"].get("category") != "failed":
                # Loss of the optional archive must not discard research already produced.
                try:
                    saved = self.vault.put(key, self.now, frame)
                except (sqlite3.Error, OSError, ValueError, TypeError):
                    saved = False
                if not saved:
                    frame = dict(frame, recording_notice="本次报告已保留，演示记录未更新，请检查存储或更换录制批次。")
            return frame
        frame = self.vault.get(key, self.now)
        ensure(frame["document"] == public_document(docs[-1]) and
               bool(frame.get("follow_up")) == bool(question), "记录与本期研究范围不符。")
        # The original sealed report (including its original usage and mode) is never rewritten.
        return dict(frame, stream=docs[-1]["stream"], recorded_playback=True)


class RecordedInteraction:
    """Replay exact interaction requests, never infer a missing reply from a similar prompt."""

    def __init__(self, vault, namespace, now, writer=None):
        self.vault, self.namespace, self.now, self.writer = vault, namespace, now, writer
        for name in ("max_wire_bytes", "output"):
            if writer is not None and hasattr(writer, name):
                setattr(self, name, getattr(writer, name))

    def __call__(self, messages):
        key = digest([self.namespace, "interaction", self.now, messages])
        if self.writer is None:
            return self.vault.get(key, self.now)
        # In a frozen rehearsal an identical turn can arrive twice (refresh,
        # double click). Reuse the actual recorded answer shown in playback.
        try:
            existing = self.vault.get(key, self.now, optional=True)
        except (sqlite3.Error, OSError):
            existing = None
        if existing is not None:
            return existing
        value = self.writer(deepcopy(messages))
        try:
            if not self.vault.put(key, self.now, value):
                return self.vault.get(key, self.now)
        except (sqlite3.Error, OSError, ValueError, TypeError):
            pass  # The workbench can still present the actual answer.
        return value
