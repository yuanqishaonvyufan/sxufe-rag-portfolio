"""Consistent PostgreSQL + immutable local-file backup; restores only into a new test target."""
import argparse
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path, PurePosixPath
from time import perf_counter
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from .postgres_store import configured_dsn
from .release_files import exclusive_file, write_json
from .release_integrity import validate_release
from .web_corpus import active_web_corpus


def file_hash(path):
    digest = sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''): digest.update(block)
    return digest.hexdigest()


def table_fingerprints(db):
    tables = [row[0] for row in db.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")]
    result = {}
    for table in tables:
        rows = [json.dumps(row[0], ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
                for row in db.execute(sql.SQL('SELECT to_jsonb(t) FROM public.{} t').format(sql.Identifier(table)))]
        rows.sort()
        result[table] = {'rows': len(rows), 'sha256': sha256('\n'.join(rows).encode()).hexdigest()}
    return result


def command(arguments, *, input_file=None, output_file=None):
    result = subprocess.run(arguments, stdin=input_file, stdout=output_file or subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    if result.returncode:
        raise RuntimeError('Local backup/restore command failed; no source data was overwritten')
    return result


def safe_target(root, relative):
    name = PurePosixPath(relative)
    if name.is_absolute() or '..' in name.parts or '\\' in relative or ':' in relative:
        raise ValueError('Unsafe archive member')
    target = (Path(root)/str(name)).resolve()
    if not target.is_relative_to(Path(root).resolve()): raise ValueError('Archive member escaped destination')
    return target


def create(root, destination, *, container='sxufe-rag-postgres'):
    root, destination = Path(root).resolve(), Path(destination).resolve()
    if destination.exists(): raise FileExistsError('Choose a new backup directory')
    destination.mkdir(parents=True)
    (destination/'files').mkdir()
    began = perf_counter()
    with exclusive_file(root/'outputs/release_locks/activation.lock'):
        corpus = active_web_corpus(root)
        validate_release(root, corpus.directory.name, require_index=True)
        with psycopg.connect(configured_dsn()) as db:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            snapshot = db.execute('SELECT pg_export_snapshot()').fetchone()[0]
            database, user = db.info.dbname, db.info.user
            with (destination/'database.dump').open('xb') as output:
                command(['docker','exec',container,'pg_dump','-U',user,'-d',database,'-Fc','--snapshot='+snapshot], output_file=output)
            tables = table_fingerprints(db)
        files = {}
        locations = ['data/raw','knowledge_base','src','prompts','outputs/source_inventory',
                     'scripts','docs','evaluation','tests','frontend/src','frontend/public','frontend/package.json',
                     'frontend/package-lock.json','frontend/index.html','frontend/vite.config.ts',
                     'frontend/tsconfig.json','frontend/tsconfig.app.json','frontend/tsconfig.node.json',
                     'Dockerfile','.dockerignore','README.md','AGENTS.md','pyproject.toml','uv.lock',
                     'docker-compose.yml','compose.atomic-postgres.yml','compose.postgres.yml',
                     'compose.rollback-final.yml']
        for relative in locations:
            base = root/relative
            paths = sorted(base.rglob('*')) if base.is_dir() else [base]
            for source in paths:
                if '__pycache__' in source.parts or not source.is_file(): continue
                if source.is_symlink() or not source.resolve().is_relative_to(root):
                    raise ValueError('Backup refuses linked or external files')
                digest = file_hash(source)
                stored = destination/'files'/digest
                if not stored.exists(): shutil.copyfile(source, stored)
                if file_hash(stored) != digest or file_hash(source) != digest:
                    raise ValueError('Source changed during backup')
                files[source.relative_to(root).as_posix()] = {'sha256': digest, 'bytes': source.stat().st_size}
        manifest = {'schema': 'local-backup-v1', 'state': 'complete', 'created_at': datetime.now(timezone.utc).isoformat(),
            'release': corpus.directory.name, 'corpus_sha256': corpus.fingerprint, 'database_user': user,
            'database_dump_sha256': file_hash(destination/'database.dump'), 'tables': tables, 'files': files,
            'elapsed_seconds': round(perf_counter()-began, 3),
            'scope': 'PostgreSQL public tables, raw originals, corpora, saved vectors, source inventory, code and prompts; no credentials'}
        write_json(destination/'manifest.json', manifest)
    verify(destination)
    return {'directory': str(destination), 'files': len(files), 'tables': len(tables),
            'release': corpus.directory.name, 'seconds': manifest['elapsed_seconds']}


def verify(directory):
    directory = Path(directory)
    manifest = json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('schema') != 'local-backup-v1' or manifest.get('state') != 'complete':
        raise ValueError('Backup is incomplete or unknown')
    if file_hash(directory/'database.dump') != manifest['database_dump_sha256']:
        raise ValueError('Database dump fingerprint mismatch')
    for relative, item in manifest['files'].items():
        safe_target(directory/'verify-only', relative)
        if not re.fullmatch('[a-f0-9]{64}', item['sha256']): raise ValueError('Invalid file digest')
        stored = directory/'files'/item['sha256']
        if stored.stat().st_size != item['bytes'] or file_hash(stored) != item['sha256']:
            raise ValueError('Backup file fingerprint mismatch')
    return manifest


def restore(directory, destination, *, database=None, container='sxufe-rag-postgres'):
    manifest = verify(directory)
    directory, destination = Path(directory), Path(destination).resolve()
    database = database or 'sxufe_restore_' + uuid4().hex[:12]
    if not re.fullmatch('sxufe_restore_[a-f0-9]{12}', database): raise ValueError('Only a new isolated restore database is allowed')
    if destination.exists(): raise FileExistsError('Restore destination already exists; never overwrite')
    began = perf_counter()
    destination.mkdir(parents=True)
    for relative, item in manifest['files'].items():
        target = safe_target(destination, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(directory/'files'/item['sha256'], target)
    user = manifest['database_user']
    command(['docker','exec',container,'createdb','-U',user,'-T','template0',database])
    with (directory/'database.dump').open('rb') as input_file:
        command(['docker','exec','-i',container,'pg_restore','-U',user,'-d',database,
                 '--exit-on-error','--single-transaction','--no-owner'], input_file=input_file)
    with psycopg.connect(make_conninfo(configured_dsn(), dbname=database)) as db:
        tables = table_fingerprints(db)
    corpus, _ = validate_release(destination, manifest['release'], require_index=True)
    checks = {'database_tables_equal': tables == manifest['tables'],
              'corpus_equal': corpus.fingerprint == manifest['corpus_sha256'],
              'all_files_equal': all(file_hash(safe_target(destination, relative)) == item['sha256']
                                     for relative, item in manifest['files'].items())}
    result = {'database': database, 'destination': str(destination), 'checks': checks,
              'backup_manifest_sha256':file_hash(directory/'manifest.json'),
              'passed': all(checks.values()), 'seconds': round(perf_counter()-began, 3),
              'original_database_overwritten': False, 'model_calls': 0,
              'vectors': 'Saved vectors retained; no existing Milvus collection modified or recreated'}
    write_json(destination/'restore_verification.json', result)
    if not result['passed']: raise ValueError('Restore verification failed; original database remains unchanged')
    return result


def restore_vectors(directory, destination, *, restore_root=None):
    """Import saved vectors once into a newly allocated collection; preserve every existing index."""
    from .embedding import EmbeddingProfile
    from .ingestion_store import PostgresIngestionStore
    from .milvus_store import MilvusVectorStore, StoreSettings, connect_milvus
    from .release_integrity import validate_index_payloads
    manifest = verify(directory)
    if restore_root is not None:
        restore_root=Path(restore_root).resolve()
        marker=json.loads((restore_root/'restore_verification.json').read_text(encoding='utf-8'))
        if (not marker.get('passed') or Path(marker['destination']).resolve()!=restore_root
            or marker.get('backup_manifest_sha256')!=file_hash(Path(directory)/'manifest.json')
            or restore_root==Path(__file__).resolve().parents[1]):
            raise ValueError('Vector binding requires a verified isolated restore from this exact backup')
    destination = Path(destination).resolve()
    destination.mkdir(parents=True,exist_ok=False)
    file = 'knowledge_base/releases/'+manifest['release']+'/'
    def saved(name):
        return json.loads((Path(directory)/'files'/manifest['files'][file+name]['sha256']).read_text(encoding='utf-8'))
    chunk_item=manifest['files'][file+'chunks.jsonl']
    chunks=[json.loads(line) for line in (Path(directory)/'files'/chunk_item['sha256']).read_text(encoding='utf-8').splitlines() if line]
    vectors=saved('vectors.json')
    jobs=PostgresIngestionStore(configured_dsn(),'restore-vectors-'+uuid4().hex)
    client,types=connect_milvus(approved=True)
    began=perf_counter()
    try:
        with jobs.allocation_lock():
            existing=[int(name.rsplit('_v',1)[1]) for name in client.list_collections() if re.fullmatch('sxufe_rag_stage10_v[1-9][0-9]*',name)]
            with jobs.connection() as db:existing += [int(row['release'][1:]) for row in db.execute('SELECT DISTINCT release FROM rag_ingestion_jobs')]
            release='v'+str(max(existing,default=1)+1)
            collection='sxufe_rag_stage10_'+release
            jobs.submit(release,'build',{'purpose':'isolated_vector_restore','source_release':manifest['release']})
            write_json(destination/'attempt.json',{'collection':collection,'state':'before_single_insert','automatic_retry':False})
            store=MilvusVectorStore(client,types,StoreSettings(collection_name=collection,
                profile=EmbeddingProfile(),corpus_sha256=manifest['corpus_sha256']))
            store.create_new();store.insert(chunks,vectors);store.open_readonly()
        validate_index_payloads(store,chunks)
        rows=client.get(collection_name=collection,ids=[chunk['chunk_id'] for chunk in chunks],output_fields=['chunk_id','vector'])
        restored={row['chunk_id']:row['vector'] for row in rows}
        maximum=max(abs(a-b) for chunk,vector in zip(chunks,vectors,strict=True)
                    for a,b in zip(vector,restored[chunk['chunk_id']],strict=True))
        result={'passed':maximum<1e-6,'collection':collection,'chunks':len(chunks),'maximum_float32_delta':maximum,
            'payloads_equal':True,'model_calls':0,'existing_collections_modified':False,'seconds':round(perf_counter()-began,3)}
        write_json(destination/'vector_restore_verification.json',result)
        if not result['passed']:raise ValueError('Restored vector values mismatch')
        if restore_root is not None:
            recovered=restore_root/'knowledge_base/releases'/release
            shutil.copytree(restore_root/'knowledge_base/releases'/manifest['release'],recovered)
            record=json.loads((recovered/'manifest.json').read_text(encoding='utf-8'))
            record.update(release=release,collection=collection,purpose='isolated_recovery',
                          recovered_from={'release':manifest['release'],'backup_manifest_sha256':file_hash(Path(directory)/'manifest.json')})
            write_json(recovered/'manifest.json',record)
            write_json(recovered/'index_started.json',{'collection':collection,'automatic_retry':False,'mode':'saved_vector_restore'})
            validate_release(restore_root,release,require_index=True)
            with exclusive_file(restore_root/'outputs/release_locks/activation.lock'):
                write_json(restore_root/'knowledge_base/web_corpus.json',{'release':release,'corpus_sha256':manifest['corpus_sha256']})
            result.update(recovery_release=release,recovery_root=str(restore_root),ready_for_isolated_start=True)
            write_json(destination/'vector_restore_verification.json',result)
            write_json(restore_root/'recovery_runtime.json',result)
        return result
    finally:client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['create','verify','restore','restore-vectors'])
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--destination', type=Path)
    parser.add_argument('--restore-root',type=Path,help='Bind restored vectors only in this verified isolated restore directory')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if args.action == 'create': result = create(root,args.directory)
    elif args.action == 'verify': result = {'verified': True, 'release': verify(args.directory)['release']}
    else:
        if not args.destination: parser.error('Restore requires a new --destination')
        result = (restore_vectors(args.directory,args.destination,restore_root=args.restore_root)
                  if args.action=='restore-vectors' else restore(args.directory,args.destination))
    print(json.dumps(result,ensure_ascii=False),flush=True)


if __name__ == '__main__': main()
