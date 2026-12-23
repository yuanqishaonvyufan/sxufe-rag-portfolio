"""Durable daily generation-token reservations shared by local API and upload probes."""
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row

from .postgres_store import StorageError, configured_dsn


class BudgetExceeded(RuntimeError):
    pass


class GenerationBudget:
    def __init__(self, dsn, namespace='local', *, token_limit=10_000_000, request_limit=300):
        self.dsn, self.namespace = dsn, namespace
        self.token_limit, self.request_limit = token_limit, request_limit
        if min(token_limit, request_limit) < 1: raise ValueError('Budget limits must be positive')
        with self.connection() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended('rag-budget-schema',0))")
            db.execute('''CREATE TABLE IF NOT EXISTS rag_generation_budget (
                namespace TEXT NOT NULL, request_id TEXT NOT NULL, day DATE NOT NULL,
                reserved BIGINT NOT NULL, used BIGINT, state TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY(namespace,request_id))''')

    @contextmanager
    def connection(self):
        try:
            with psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=5) as db:
                db.execute("SET LOCAL lock_timeout='5s'")
                db.execute("SET LOCAL statement_timeout='10s'")
                yield db
        except psycopg.Error:
            raise StorageError('Generation budget storage unavailable') from None

    @staticmethod
    def day():
        return datetime.now(timezone(timedelta(hours=8))).date()

    def reserve(self, request_id, amount):
        if type(amount) is not int or amount <= 0: raise ValueError('Invalid generation reservation')
        with self.connection() as db:
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('rag-budget:'+self.namespace,))
            if db.execute('SELECT 1 FROM rag_generation_budget WHERE namespace=%s AND request_id=%s',
                          (self.namespace,request_id)).fetchone():
                raise BudgetExceeded('请求已登记，不能重复调用模型。')
            row = db.execute('''SELECT count(*) n,coalesce(sum(coalesce(used,reserved)),0) total
                FROM rag_generation_budget WHERE namespace=%s AND day=%s''',(self.namespace,self.day())).fetchone()
            if row['n'] >= self.request_limit or row['total'] + amount > self.token_limit:
                raise BudgetExceeded('今日本机模型额度不足，未发送新的模型请求。')
            db.execute("INSERT INTO rag_generation_budget(namespace,request_id,day,reserved,state) VALUES (%s,%s,%s,%s,'in_flight')",
                       (self.namespace,request_id,self.day(),amount))

    def finish(self, request_id, usage=None):
        usage = usage or {}
        counts = [usage.get('input_tokens'),usage.get('output_tokens')]
        known = all(type(value) is int and value >= 0 for value in counts)
        with self.connection() as db:
            changed = db.execute('''UPDATE rag_generation_budget SET used=%s,state=%s
                WHERE namespace=%s AND request_id=%s AND state='in_flight' ''',
                (sum(counts) if known else None,'complete' if known else 'unknown',self.namespace,request_id)).rowcount
            if changed != 1: raise StorageError('Generation reservation ownership changed')

    def summary(self):
        with self.connection() as db:
            row = db.execute('''SELECT count(*) requests,coalesce(sum(coalesce(used,reserved)),0) committed_tokens,
                count(*) FILTER(WHERE state<>'complete') unresolved FROM rag_generation_budget
                WHERE namespace=%s AND day=%s''',(self.namespace,self.day())).fetchone()
        return {**row,'token_limit':self.token_limit,'request_limit':self.request_limit}


def configured_budget():
    dsn = configured_dsn()
    if not dsn: return None
    return GenerationBudget(dsn,os.environ.get('SXUFE_BUDGET_NAMESPACE','local'),
        token_limit=int(os.environ.get('SXUFE_DAY_GENERATION_TOKENS','10000000')),
        request_limit=int(os.environ.get('SXUFE_DAY_REQUEST_LIMIT','300')))


def budgeted_answer(budget, identifier, engine, question, previous):
    if budget is None: return engine.answer(question,previous)
    from .generation_config import CONVERSATION_FLASH_PROFILE
    extra = (CONVERSATION_FLASH_PROFILE.max_input_tokens + CONVERSATION_FLASH_PROFILE.max_output_tokens) if previous else 0
    budget.reserve(identifier,engine.generation_reservation+extra)
    try:
        result = engine.answer(question,previous)
    except BaseException:
        budget.finish(identifier)
        raise
    budget.finish(identifier,result.get('usage'))
    return result
