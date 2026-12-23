"""Local-only conversation persistence; pending requests are never automatically replayed."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


class RequestConflict(ValueError):
    pass


class ConversationStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                    question TEXT NOT NULL, state TEXT NOT NULL, result TEXT, error TEXT,
                    created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS session_messages ON messages(session_id, created_at);
            """)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def recover_interrupted(self):
        """Called only by the single-worker entry point before it serves requests."""
        with self.connection() as db:
            return db.execute("UPDATE messages SET state='failed', error=? WHERE state='in_flight'",
                              ("服务曾中断，原请求结果未知。可手动重新提问。",)).rowcount

    def create(self):
        stamp, sid = now(), uuid4().hex
        with self.connection() as db:
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (sid, "新的咨询", stamp, stamp))
        return self.get(sid)

    def list(self):
        with self.connection() as db:
            return [dict(r) for r in db.execute("SELECT * FROM sessions ORDER BY updated_at DESC LIMIT 100")]

    def get(self, sid):
        with self.connection() as db:
            row = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            if row is None:
                raise KeyError(sid)
            messages = [dict(r) for r in db.execute(
                "SELECT * FROM messages WHERE session_id=? ORDER BY created_at, rowid", (sid,))]
        for message in messages:
            message["result"] = json.loads(message["result"]) if message["result"] else None
        return {**dict(row), "messages": messages}

    def reserve(self, sid, request_id, question):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT * FROM messages WHERE id=?", (request_id,)).fetchone()
            if previous:
                if previous["session_id"] != sid or previous["question"] != question:
                    raise RequestConflict("请求标识已经用于其他问题，请重新发起提问。")
                if previous["state"] == "complete":
                    return json.loads(previous["result"])
                raise RequestConflict("这次请求已发送或结果未知，不会自动重复调用。请刷新查看记录。")
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
                raise KeyError(sid)
            if db.execute("SELECT 1 FROM messages WHERE session_id=? AND state='in_flight'", (sid,)).fetchone():
                raise RequestConflict("此会话仍有问题正在处理，请稍后再问。")
            stamp = now()
            db.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?)",
                       (request_id, sid, question, "in_flight", None, None, stamp))
            db.execute("UPDATE sessions SET title=CASE WHEN title='新的咨询' THEN ? ELSE title END, updated_at=? WHERE id=?",
                       (question[:28], stamp, sid))
        return None

    def delete(self, sid):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
                raise KeyError(sid)
            if db.execute("SELECT 1 FROM messages WHERE session_id=? AND state='in_flight'", (sid,)).fetchone():
                raise RequestConflict("会话仍有问题正在处理，暂时不能删除。")
            db.execute("DELETE FROM messages WHERE session_id=?", (sid,))
            db.execute("DELETE FROM sessions WHERE id=?", (sid,))

    def finish(self, request_id, result=None, error=None):
        with self.connection() as db:
            db.execute("UPDATE messages SET state=?,result=?,error=? WHERE id=? AND state='in_flight'",
                       ("failed" if error else "complete",
                        json.dumps(result, ensure_ascii=False) if result is not None else None, error, request_id))
            db.execute("UPDATE sessions SET updated_at=? WHERE id=(SELECT session_id FROM messages WHERE id=?)",
                       (now(), request_id))
