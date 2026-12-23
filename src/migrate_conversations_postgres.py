"""Copy a read-only SQLite snapshot into an empty PG namespace and verify every record."""
import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from psycopg.types.json import Jsonb
from .postgres_store import PostgresConversationStore, configured_dsn


def migrate(snapshot, store):
    with closing(sqlite3.connect(Path(snapshot).resolve().as_uri()+'?mode=ro',uri=True)) as source:
        source.row_factory=sqlite3.Row
        sessions=[dict(r) for r in source.execute('SELECT * FROM sessions ORDER BY created_at,rowid')]
        messages=[dict(r) for r in source.execute('SELECT * FROM messages ORDER BY created_at,rowid')]
    for message in messages:
        message['result']=json.loads(message['result']) if message['result'] else None
    with store.connection(lock=True) as db:
        if db.execute('SELECT 1 FROM rag_sessions WHERE namespace=%s LIMIT 1',(store.namespace,)).fetchone():
            raise FileExistsError('Target namespace is not empty; refusing to overwrite conversations')
        for s in sessions:
            db.execute('INSERT INTO rag_sessions VALUES (%s,%s,%s,%s,%s)',(store.namespace,s['id'],s['title'],s['created_at'],s['updated_at']))
        for m in messages:
            db.execute('''INSERT INTO rag_messages(namespace,id,session_id,question,state,result,error,created_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)''',(store.namespace,m['id'],m['session_id'],m['question'],m['state'],
                    Jsonb(m['result']) if m['result'] is not None else None,m['error'],m['created_at']))
        # Verify before commit. JSONB is compared as decoded objects, not serialized key order.
        copied_sessions=list(db.execute('SELECT id,title,created_at,updated_at FROM rag_sessions WHERE namespace=%s',(store.namespace,)))
        copied_messages=list(db.execute('SELECT id,session_id,question,state,result,error,created_at FROM rag_messages WHERE namespace=%s ORDER BY sequence',(store.namespace,)))
        if sorted(sessions,key=lambda x:x['id'])!=sorted(copied_sessions,key=lambda x:x['id']) or messages!=copied_messages:
            raise ValueError('Migrated records differ; transaction rolled back')
    return {'sessions':len(sessions),'messages':len(messages),'all_record_values_verified':True,
            'source_modified':False,'target_namespace':store.namespace}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--namespace',default='local')
    args=parser.parse_args()
    if args.report.exists():raise FileExistsError('Migration report exists')
    result=migrate(args.snapshot,PostgresConversationStore(configured_dsn(),args.namespace))
    args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))
