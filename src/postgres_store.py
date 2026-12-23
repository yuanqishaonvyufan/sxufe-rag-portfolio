"""PostgreSQL conversation persistence with transaction-scoped namespace locking."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from .web_store import RequestConflict, now


class StorageError(RuntimeError):
    """Sanitized database failure: never expose a DSN or SQL payload."""


def configured_dsn():
    if path := os.environ.get('SXUFE_POSTGRES_DSN_FILE'):
        try:
            dsn=Path(path).read_text(encoding='utf-8').strip()
        except OSError:
            raise StorageError('Conversation database configuration unavailable') from None
        if not dsn:
            raise StorageError('Conversation database configuration unavailable')
        return dsn
    return os.environ.get('SXUFE_POSTGRES_DSN', '').strip()


class PostgresConversationStore:
    def __init__(self, dsn, namespace='local'):
        self._dsn, self.namespace = dsn, namespace
        with self.connection() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS rag_sessions (
                namespace TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(namespace,id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS rag_messages (
                sequence BIGINT GENERATED ALWAYS AS IDENTITY,
                namespace TEXT NOT NULL, id TEXT NOT NULL, session_id TEXT NOT NULL,
                question TEXT NOT NULL, state TEXT NOT NULL, result JSONB, error TEXT, created_at TEXT NOT NULL,
                PRIMARY KEY(namespace,id), FOREIGN KEY(namespace,session_id) REFERENCES rag_sessions(namespace,id))''')
            db.execute('CREATE INDEX IF NOT EXISTS rag_session_messages ON rag_messages(namespace,session_id,sequence)')
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS rag_one_inflight ON rag_messages(namespace,session_id) WHERE state='in_flight'")

    @contextmanager
    def connection(self, *, lock=False):
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row, connect_timeout=5) as db:
                db.execute("SET LOCAL lock_timeout='5s'")
                db.execute("SET LOCAL statement_timeout='10s'")
                if lock:
                    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('rag:'+self.namespace,))
                yield db
        except psycopg.Error:
            raise StorageError('Conversation database unavailable') from None

    def health(self):
        with self.connection() as db:
            db.execute('SELECT 1 FROM rag_sessions LIMIT 1')

    def recover_interrupted(self):
        with self.connection(lock=True) as db:
            return db.execute("UPDATE rag_messages SET state='failed',error=%s WHERE namespace=%s AND state='in_flight'",
                ('服务曾中断，原请求结果未知。可手动重新提问。', self.namespace)).rowcount

    def create(self):
        stamp,sid=now(),uuid4().hex
        with self.connection() as db:
            db.execute('INSERT INTO rag_sessions VALUES (%s,%s,%s,%s,%s)',(self.namespace,sid,'新的咨询',stamp,stamp))
        return self.get(sid)

    def list(self):
        with self.connection() as db:
            return list(db.execute('SELECT id,title,created_at,updated_at FROM rag_sessions WHERE namespace=%s ORDER BY updated_at DESC LIMIT 100',(self.namespace,)))

    def get(self,sid):
        with self.connection() as db:
            row=db.execute('SELECT id,title,created_at,updated_at FROM rag_sessions WHERE namespace=%s AND id=%s',(self.namespace,sid)).fetchone()
            if row is None:raise KeyError(sid)
            messages=list(db.execute('''SELECT id,session_id,question,state,result,error,created_at FROM rag_messages
                WHERE namespace=%s AND session_id=%s ORDER BY sequence''',(self.namespace,sid)))
        return {**row,'messages':messages}

    def reserve(self,sid,request_id,question):
        with self.connection(lock=True) as db:
            previous=db.execute('SELECT * FROM rag_messages WHERE namespace=%s AND id=%s',(self.namespace,request_id)).fetchone()
            if previous:
                if previous['session_id']!=sid or previous['question']!=question:
                    raise RequestConflict('请求标识已经用于其他问题，请重新发起提问。')
                if previous['state']=='complete':return previous['result']
                raise RequestConflict('这次请求已发送或结果未知，不会自动重复调用。请刷新查看记录。')
            if not db.execute('SELECT 1 FROM rag_sessions WHERE namespace=%s AND id=%s',(self.namespace,sid)).fetchone():raise KeyError(sid)
            if db.execute("SELECT 1 FROM rag_messages WHERE namespace=%s AND session_id=%s AND state='in_flight'",(self.namespace,sid)).fetchone():
                raise RequestConflict('此会话仍有问题正在处理，请稍后再问。')
            stamp=now()
            db.execute('''INSERT INTO rag_messages(namespace,id,session_id,question,state,created_at)
                VALUES (%s,%s,%s,%s,'in_flight',%s)''',(self.namespace,request_id,sid,question,stamp))
            db.execute("UPDATE rag_sessions SET title=CASE WHEN title='新的咨询' THEN %s ELSE title END,updated_at=%s WHERE namespace=%s AND id=%s",(question[:28],stamp,self.namespace,sid))
        return None

    def finish(self,request_id,result=None,error=None):
        from psycopg.types.json import Jsonb
        with self.connection(lock=True) as db:
            row=db.execute('''UPDATE rag_messages SET state=%s,result=%s,error=%s WHERE namespace=%s AND id=%s
                AND state='in_flight' RETURNING session_id''',('failed' if error else 'complete',Jsonb(result) if result is not None else None,error,self.namespace,request_id)).fetchone()
            if row:db.execute('UPDATE rag_sessions SET updated_at=%s WHERE namespace=%s AND id=%s',(now(),self.namespace,row['session_id']))

    def delete(self,sid):
        with self.connection(lock=True) as db:
            if not db.execute('SELECT 1 FROM rag_sessions WHERE namespace=%s AND id=%s',(self.namespace,sid)).fetchone():raise KeyError(sid)
            if db.execute("SELECT 1 FROM rag_messages WHERE namespace=%s AND session_id=%s AND state='in_flight'",(self.namespace,sid)).fetchone():
                raise RequestConflict('会话仍有问题正在处理，暂时不能删除。')
            db.execute('DELETE FROM rag_messages WHERE namespace=%s AND session_id=%s',(self.namespace,sid))
            db.execute('DELETE FROM rag_sessions WHERE namespace=%s AND id=%s',(self.namespace,sid))


def conversation_store(path, *, namespace='local', dsn=None):
    dsn=dsn or configured_dsn()
    if namespace=='local':namespace=os.environ.get('SXUFE_POSTGRES_NAMESPACE',namespace)
    if dsn:return PostgresConversationStore(dsn,namespace)
    from .web_store import ConversationStore
    return ConversationStore(path)
