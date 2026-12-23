"""Access and spending limits for a single-worker temporary Web trial."""

import base64
import binascii
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from threading import BoundedSemaphore

from fastapi.responses import JSONResponse

from .generation_config import SCOPED_FLASH_PROFILE, CONVERSATION_FLASH_PROFILE, WEB_REVIEW_PROFILE
from .web_observability import provider_usage
from .web_store import ConversationStore

COOKIE = "sxufe_trial_browser"
AUTH_FAILURE_LIMIT = 15
AUTH_WINDOW_SECONDS = 60
AUTH_LIFETIME_SECONDS = 7 * 24 * 3600
QUESTION_LIMIT = 500
CONCURRENT_QUESTIONS = 8
MIN_SESSION_INTERVAL = 5
DAY_REQUEST_LIMIT = 300
DAY_GENERATION_TOKENS = 4_000_000
RESERVED_TOKENS = SCOPED_FLASH_PROFILE.max_input_tokens + SCOPED_FLASH_PROFILE.max_output_tokens
CONVERSATION_RESERVED_TOKENS = CONVERSATION_FLASH_PROFILE.max_input_tokens + CONVERSATION_FLASH_PROFILE.max_output_tokens
SHANGHAI = timezone(timedelta(hours=8))


class TrialLimit(RuntimeError):
    def __init__(self, status, detail):
        self.status, self.detail = status, detail


class TrialAccess:
    def __init__(self, directory, password):
        if not 20 <= len(password) <= 128 or not re.fullmatch(r"[\x21-\x7e]+", password):
            raise ValueError("试用口令须为至少 20 位的可见 ASCII 字符。")
        self.directory = directory
        self._credential = ("trial:" + password).encode()
        self.ledger = TrialBudget(directory)
        self._key = hmac.digest(self.ledger.cookie_key(), self._credential, "sha256")

    def _session_expiry(self, cookie):
        identity = self._cookie_identity(cookie)
        return self.ledger.auth_session(identity) if identity else None

    def has_active_session(self, cookie):
        expires = self._session_expiry(cookie)
        return expires is not None and expires > time.time()

    def authorize(self, request):
        expires = self._session_expiry(request.cookies.get(COOKIE))
        if expires is not None:
            return expires > time.time()
        header = request.headers.get("authorization", "")
        scheme, _, encoded = header.partition(" ")
        if scheme.lower() == "basic" and len(encoded) <= 512:
            try:
                credential = base64.b64decode(encoded, validate=True)
                if self.ledger.auth_throttled():
                    raise TrialLimit(429, "口令尝试过于频繁，请一分钟后再试。")
                if hmac.compare_digest(credential, self._credential):
                    return True
                self.ledger.auth_failure()
            except (binascii.Error, ValueError):
                pass
        return False

    def approve_host(self, host):
        return host in {"127.0.0.1", "localhost", "testserver"} or bool(
            re.fullmatch(r"[a-z0-9-]+\.(?:trycloudflare\.com|ngrok-free\.(?:app|dev)|ngrok\.app)", host or "")
        )

    def _cookie_identity(self, cookie):
        value, _, tag = (cookie or "").partition(".")
        if (re.fullmatch(r"[a-f0-9]{32}", value) and re.fullmatch(r"[a-f0-9]{64}", tag)
                and hmac.compare_digest(self._sign(value), tag)):
            return value
        return None

    def identity(self, cookie):
        value = self._cookie_identity(cookie)
        if value:
            if self.ledger.auth_session(value) is None:
                self.ledger.grant_session(value)
            return value, None
        value = secrets.token_hex(16)
        self.ledger.grant_session(value)
        return value, value + "." + self._sign(value)

    def login(self, password, current_cookie=None):
        if self.ledger.auth_throttled():
            raise TrialLimit(429, "口令尝试过于频繁，请一分钟后再试。")
        if not hmac.compare_digest(("trial:" + password).encode(), self._credential):
            self.ledger.auth_failure()
            return None
        if self.has_active_session(current_cookie):
            return current_cookie
        return self.identity(None)[1]

    def logout(self, cookie):
        identity = self._cookie_identity(cookie)
        if identity:
            self.ledger.revoke_session(identity)

    def _sign(self, value):
        return hmac.digest(self._key, value.encode(), "sha256").hex()

    def store(self, browser):
        return ConversationStore(self.directory / "browsers" / browser / "conversations.sqlite3")

    def answer(self, rag, session, request_id, question, previous):
        from .web_conversation import conversation_turns

        base = getattr(rag, "generation_reservation", None)
        reservation = (base if type(base) is int else RESERVED_TOKENS) + (CONVERSATION_RESERVED_TOKENS if conversation_turns(previous) else 0)
        with self.ledger.generation(session, request_id, reservation=reservation) as usage:
            token = provider_usage.set(usage)
            try:
                result = rag.answer(question, previous)
                usage.update({key: result.get("usage", {}).get(key) for key in ("input_tokens", "output_tokens")})
                usage["success"] = not result.get("failure")
                return result
            finally:
                provider_usage.reset(token)

    def recover(self):
        sessions = self.directory / "browsers"
        for database in sessions.glob("*/conversations.sqlite3"):
            ConversationStore(database).recover_interrupted()
        self.ledger.recover()


def unauthenticated():
    return JSONResponse({"detail": "请输入试用用户名和口令。"}, status_code=401, headers={
        "WWW-Authenticate": 'Basic realm="SXUFE RAG Trial", charset="UTF-8"', "Cache-Control": "no-store",
    })


def day_key():
    return datetime.now(SHANGHAI).date().isoformat()


class TrialBudget:
    def __init__(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        self.enabled = directory / "enabled"
        self.path = directory / "usage.sqlite3"
        self.slot = BoundedSemaphore(CONCURRENT_QUESTIONS)
        with self.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, day TEXT NOT NULL, session TEXT NOT NULL, began REAL NOT NULL,
                state TEXT NOT NULL, reserved INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
                embedding_tokens INTEGER, rerank_tokens INTEGER, elapsed_ms INTEGER)""")
            db.execute("CREATE TABLE IF NOT EXISTS trial_settings (key TEXT PRIMARY KEY, value BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS rejections (day TEXT, status INTEGER, total INTEGER, PRIMARY KEY(day,status))")
            db.execute("CREATE TABLE IF NOT EXISTS auth_sessions (id TEXT PRIMARY KEY, expires REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS auth_failures (window INTEGER PRIMARY KEY, total INTEGER NOT NULL)")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def cookie_key(self):
        with self.connection() as db:
            db.execute("INSERT OR IGNORE INTO trial_settings VALUES ('cookie_key', ?)", (secrets.token_bytes(32),))
            return db.execute("SELECT value FROM trial_settings WHERE key='cookie_key'").fetchone()[0]

    def auth_session(self, identity):
        with self.connection() as db:
            row = db.execute("SELECT expires FROM auth_sessions WHERE id=?", (identity,)).fetchone()
            return row[0] if row else None

    def grant_session(self, identity):
        with self.connection() as db:
            db.execute("INSERT OR IGNORE INTO auth_sessions VALUES (?,?)", (identity, time.time() + AUTH_LIFETIME_SECONDS))

    def revoke_session(self, identity):
        with self.connection() as db:
            db.execute("INSERT INTO auth_sessions VALUES (?,0) ON CONFLICT(id) DO UPDATE SET expires=0", (identity,))

    def auth_throttled(self):
        with self.connection() as db:
            row = db.execute("SELECT total FROM auth_failures WHERE window=?", (int(time.time() // AUTH_WINDOW_SECONDS),)).fetchone()
        return bool(row and row[0] >= AUTH_FAILURE_LIMIT)

    def auth_failure(self):
        with self.connection() as db:
            db.execute("INSERT INTO auth_failures VALUES (?,1) ON CONFLICT(window) DO UPDATE SET total=total+1",
                       (int(time.time() // AUTH_WINDOW_SECONDS),))

    def note_rejection(self, status):
        with self.connection() as db:
            db.execute("INSERT INTO rejections VALUES (?,?,1) ON CONFLICT(day,status) DO UPDATE SET total=total+1",
                       (day_key(), status))

    @contextmanager
    def generation(self, session, request_id, *, reservation=RESERVED_TOKENS):
        if not self.enabled.is_file():
            raise TrialLimit(503, "本轮试用已暂停。")
        if not self.slot.acquire(blocking=False):
            raise TrialLimit(429, f"已有 {CONCURRENT_QUESTIONS} 个问题正在处理，请稍后再试。")
        started = time.monotonic()
        usage = {}
        admitted = False
        try:
            self.reserve(session, request_id, reservation=reservation)
            admitted = True
            yield usage
        finally:
            try:
                if admitted:
                    self.finish(request_id, usage, round((time.monotonic() - started) * 1000))
            finally:
                self.slot.release()

    def reserve(self, session, request_id, *, reservation=RESERVED_TOKENS):
        if not self.enabled.is_file():
            raise TrialLimit(503, "本轮试用已暂停。")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            day = day_key()
            now = time.time()
            count, tokens = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(reserved), 0) FROM requests WHERE day=?", (day,)
            ).fetchone()
            last, = db.execute("SELECT MAX(began) FROM requests WHERE session=?", (session,)).fetchone()
            if last is not None and now - last < MIN_SESSION_INTERVAL:
                raise TrialLimit(429, f"同一会话两次提问请间隔至少 {MIN_SESSION_INTERVAL} 秒。")
            if count >= DAY_REQUEST_LIMIT or tokens + reservation > DAY_GENERATION_TOKENS:
                raise TrialLimit(429, "今日试用额度已用完，请明天再试。")
            if db.execute("SELECT 1 FROM requests WHERE id=?", (request_id,)).fetchone():
                raise TrialLimit(409, "这次请求已登记，请刷新查看结果。")
            db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (request_id, day, session, now, "pending", reservation,
                        None, None, None, None, None))

    def finish(self, request_id, usage, elapsed_ms):
        actual = [usage.get(key) for key in ("input_tokens", "output_tokens", "embedding_tokens", "rerank_tokens")]
        generated = actual[:2]
        reserved = (sum(generated) if all(type(n) is int and n >= 0 for n in generated)
                    and not usage.get("generation_unknown") else None)
        state = "success" if usage.get("success") else "failed"
        with self.connection() as db:
            db.execute("""UPDATE requests SET state=?,reserved=COALESCE(?,reserved),input_tokens=?,output_tokens=?,
                        embedding_tokens=?,rerank_tokens=?,elapsed_ms=? WHERE id=? AND state='pending'""",
                       (state, reserved, *actual, elapsed_ms, request_id))

    def recover(self):
        with self.connection() as db:
            db.execute("UPDATE requests SET state='unknown' WHERE state='pending'")
