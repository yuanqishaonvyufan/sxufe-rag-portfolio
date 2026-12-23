"""Durable local ingestion jobs in the existing PostgreSQL database."""
import json
from contextlib import contextmanager
from hashlib import sha256
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .postgres_store import StorageError
from .release_integrity import release_directory


class JobConflict(RuntimeError):
    pass


class PostgresIngestionStore:
    def __init__(self, dsn, namespace):
        if not dsn:
            raise StorageError('Configure the local PostgreSQL ingestion database')
        self._dsn, self.namespace = dsn, namespace
        with self.connection() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended('rag-ingestion-schema-v1',0))")
            db.execute('''CREATE TABLE IF NOT EXISTS rag_ingestion_jobs (
                namespace TEXT NOT NULL, id TEXT NOT NULL, release TEXT NOT NULL,
                stage TEXT NOT NULL CHECK (stage IN ('build','index')),
                state TEXT NOT NULL CHECK (state IN ('queued','running','succeeded','failed','interrupted','cancelled')),
                request_sha256 TEXT NOT NULL, payload JSONB NOT NULL,
                progress JSONB NOT NULL DEFAULT '{}', result JSONB, error_code TEXT,
                owner TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(), started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
                PRIMARY KEY(namespace,id), UNIQUE(namespace,release,stage))''')
            db.execute("ALTER TABLE rag_ingestion_jobs ADD COLUMN IF NOT EXISTS operation_key TEXT NOT NULL DEFAULT ''")
            constraints = list(db.execute("SELECT conname,pg_get_constraintdef(oid) AS definition FROM pg_constraint WHERE conrelid='rag_ingestion_jobs'::regclass"))
            for item in constraints:
                definition = item['definition']
                name = psycopg.sql.Identifier(item['conname'])
                if (definition.startswith('CHECK') and 'stage' in definition and 'probe' not in definition
                        or definition == 'UNIQUE (namespace, release, stage)'):
                    db.execute(psycopg.sql.SQL('ALTER TABLE rag_ingestion_jobs DROP CONSTRAINT {}').format(name))
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS rag_ingestion_operation ON rag_ingestion_jobs(namespace,release,stage,operation_key)")
            if not any('publish' in item['definition'] for item in constraints):
                for item in constraints:
                    if item['definition'].startswith('CHECK') and 'probe' in item['definition']:
                        db.execute(psycopg.sql.SQL('ALTER TABLE rag_ingestion_jobs DROP CONSTRAINT {}').format(psycopg.sql.Identifier(item['conname'])))
                db.execute("ALTER TABLE rag_ingestion_jobs ADD CONSTRAINT rag_ingestion_stage_v2 CHECK(stage IN ('build','index','probe','publish','rollback'))")
            db.execute('''CREATE TABLE IF NOT EXISTS rag_ingestion_workers (
                namespace TEXT PRIMARY KEY, owner TEXT NOT NULL, heartbeat_at TIMESTAMPTZ NOT NULL,
                job_id TEXT, state TEXT NOT NULL)''')

    @contextmanager
    def connection(self):
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row, connect_timeout=5) as db:
                db.execute("SET LOCAL lock_timeout='5s'")
                db.execute("SET LOCAL statement_timeout='10s'")
                yield db
        except psycopg.Error:
            raise StorageError('Ingestion database unavailable') from None

    @contextmanager
    def worker_lock(self, project_key):
        """One parser worker per project, including across namespaces and restarts."""
        try:
            with psycopg.connect(self._dsn, autocommit=True, connect_timeout=5) as db:
                locked = db.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0))',
                                    ('rag-ingestion:' + project_key,)).fetchone()[0]
                if not locked:
                    raise JobConflict('Another ingestion worker is active for this project')
                yield db
        except psycopg.Error:
            raise StorageError('Ingestion worker lock unavailable') from None

    def allocation_lock(self):
        return self.worker_lock('release-allocation')

    def submit(self, release, stage, payload, *, operation_key=''):
        release_directory('.', release)
        if stage not in {'build', 'index', 'probe', 'publish', 'rollback'}:
            raise ValueError('Unknown ingestion stage')
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False)
        digest, identifier = sha256(encoded.encode()).hexdigest(), uuid4().hex
        with self.connection() as db:
            db.execute('''INSERT INTO rag_ingestion_jobs(namespace,id,release,stage,state,request_sha256,payload,operation_key)
                VALUES (%s,%s,%s,%s,'queued',%s,%s,%s) ON CONFLICT(namespace,release,stage,operation_key) DO NOTHING''',
                (self.namespace, identifier, release, stage, digest, Jsonb(payload), operation_key))
            job = db.execute('SELECT * FROM rag_ingestion_jobs WHERE namespace=%s AND release=%s AND stage=%s AND operation_key=%s',
                             (self.namespace, release, stage, operation_key)).fetchone()
            if job['request_sha256'] != digest:
                raise JobConflict('Release task already exists with a different immutable request')
        return job

    def heartbeat(self, owner, *, job_id=None, state='idle'):
        with self.connection() as db:
            db.execute('''INSERT INTO rag_ingestion_workers VALUES (%s,%s,now(),%s,%s)
                ON CONFLICT(namespace) DO UPDATE SET owner=excluded.owner,heartbeat_at=excluded.heartbeat_at,
                job_id=excluded.job_id,state=excluded.state''', (self.namespace, owner, job_id, state))

    def worker_status(self):
        with self.connection() as db:
            row = db.execute('''SELECT state,job_id,heartbeat_at,
                EXTRACT(EPOCH FROM now()-heartbeat_at) AS age_seconds
                FROM rag_ingestion_workers WHERE namespace=%s''', (self.namespace,)).fetchone()
        return {**row, 'online': float(row['age_seconds']) < 20} if row else {'online': False, 'state': 'unknown'}

    def get(self, identifier):
        with self.connection() as db:
            job = db.execute('SELECT * FROM rag_ingestion_jobs WHERE namespace=%s AND id=%s',
                             (self.namespace, identifier)).fetchone()
        if job is None:
            raise KeyError(identifier)
        return job

    def list(self):
        with self.connection() as db:
            return list(db.execute('SELECT * FROM rag_ingestion_jobs WHERE namespace=%s ORDER BY created_at DESC LIMIT 100',
                                   (self.namespace,)))

    def recover_interrupted(self):
        # Call only after acquiring the live session lock. Stale timestamps alone
        # must never revoke a worker that is still parsing or writing an index.
        with self.connection() as db:
            return db.execute("""UPDATE rag_ingestion_jobs SET state='interrupted',
                error_code='worker_interrupted',finished_at=now() WHERE namespace=%s AND state='running'""",
                (self.namespace,)).rowcount

    def claim(self, owner):
        with self.connection() as db:
            return db.execute("""UPDATE rag_ingestion_jobs SET state='running',owner=%s,
                started_at=now(),finished_at=NULL,error_code=NULL,attempts=attempts+1
                WHERE (namespace,id)=(SELECT namespace,id FROM rag_ingestion_jobs
                WHERE namespace=%s AND state='queued' ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1)
                RETURNING *""", (owner, self.namespace)).fetchone()

    def progress(self, identifier, owner, event):
        with self.connection() as db:
            changed = db.execute("""UPDATE rag_ingestion_jobs SET progress=%s
                WHERE namespace=%s AND id=%s AND owner=%s AND state='running'""",
                (Jsonb(event), self.namespace, identifier, owner)).rowcount
            if not changed:
                raise JobConflict('Task ownership changed; stop before another operation')

    def finish(self, identifier, owner, *, result=None, error_code=None):
        with self.connection() as db:
            changed = db.execute("""UPDATE rag_ingestion_jobs SET state=%s,result=%s,error_code=%s,finished_at=now()
                WHERE namespace=%s AND id=%s AND owner=%s AND state='running'""",
                ('failed' if error_code else 'succeeded', Jsonb(result), error_code, self.namespace, identifier, owner)).rowcount
            if not changed:
                raise JobConflict('Task ownership changed; outcome not overwritten')

    def retry_build(self, identifier):
        with self.connection() as db:
            row = db.execute("""UPDATE rag_ingestion_jobs SET state='queued',owner=NULL,error_code=NULL,
                finished_at=NULL WHERE namespace=%s AND id=%s AND stage='build' AND state IN ('failed','interrupted')
                RETURNING id""", (self.namespace, identifier)).fetchone()
            if row is None:
                raise JobConflict('Only an explicitly interrupted/failed local build can resume; index calls are never replayed')

    def cancel(self, identifier):
        with self.connection() as db:
            row = db.execute("""UPDATE rag_ingestion_jobs SET state='cancelled',finished_at=now()
                WHERE namespace=%s AND id=%s AND state='queued' RETURNING id""", (self.namespace, identifier)).fetchone()
            if row is None:
                raise JobConflict('Only a queued task can be cancelled safely')
