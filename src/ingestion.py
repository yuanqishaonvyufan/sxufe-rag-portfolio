"""Submit/status/worker commands for durable local ingestion; never auto-activate."""
import argparse
import json
import time
from pathlib import Path

from .embedding import EmbeddingProfile
from .ingestion_store import PostgresIngestionStore
from .ingestion_worker import project_key, run_once
from .mineru_parser import PARSER_VERSION
from .build_mineru_release import parser_signature
from .postgres_store import configured_dsn
from .postgres_store import StorageError
from .ingestion_store import JobConflict
from .release_integrity import validate_release, validated_documents
from .web_corpus import active_web_corpus


def public_job(job):
    return {key: value for key, value in job.items() if key not in {'payload', 'owner'}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--namespace', help='Optional isolated operator/test namespace')
    commands = parser.add_subparsers(dest='command', required=True)
    submit = commands.add_parser('submit')
    submit.add_argument('--release', required=True)
    submit.add_argument('--stage', choices=['build', 'index'], default='build')
    submit.add_argument('--catalog', type=Path)
    submit.add_argument('--reuse-release', help='Previous verified release for exact embedding input reuse')
    submit.add_argument('--allow-cloud', action='store_true', help='Explicitly permit paid embedding for this index task')
    status = commands.add_parser('status')
    status.add_argument('--id')
    for action in ('retry-build', 'cancel'):
        commands.add_parser(action).add_argument('--id', required=True)
    worker = commands.add_parser('worker')
    worker.add_argument('--watch', action='store_true', help='Stay active; only one parser worker per project')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    store = PostgresIngestionStore(configured_dsn(), args.namespace or 'ingestion-' + project_key(root)[:24])
    if args.command == 'submit':
        if args.stage == 'build':
            catalog = json.loads(args.catalog.read_text(encoding='utf-8')) if args.catalog else active_web_corpus(root).catalog()
            validated_documents(root, catalog)
            payload = {'catalog': catalog, 'parser_version': parser_signature(catalog)}
        else:
            if not args.allow_cloud:
                parser.error('Index submission requires --allow-cloud; it can create embedding charges')
            corpus, _ = validate_release(root, args.release)
            payload = {'corpus_sha256': corpus.fingerprint, 'embedding_profile': EmbeddingProfile().fingerprint}
            reuse = args.reuse_release or active_web_corpus(root).directory.name
            if reuse.startswith('v'):
                previous, _ = validate_release(root, reuse, require_index=True)
                payload.update(reuse_release=reuse, reuse_fingerprint=previous.fingerprint)
        result = public_job(store.submit(args.release, args.stage, payload))
    elif args.command == 'status':
        result = public_job(store.get(args.id)) if args.id else [public_job(row) for row in store.list()]
    elif args.command == 'retry-build':
        store.retry_build(args.id)
        result = public_job(store.get(args.id))
    elif args.command == 'cancel':
        store.cancel(args.id)
        result = public_job(store.get(args.id))
    else:
        while True:
            try:
                job = run_once(root, store)
            except (StorageError, JobConflict) as error:
                print(json.dumps({'state': 'waiting', 'error_code': type(error).__name__, 'automatic_job_replay': False}), flush=True)
                if not args.watch:
                    raise SystemExit(2)
                time.sleep(5)
                continue
            event = {key: job.get(key) for key in ('id', 'release', 'stage', 'state', 'error_code')} if job else {'state': 'idle'}
            print(json.dumps(event, default=str), flush=True)
            if not args.watch:
                return
            time.sleep(2)
    print(json.dumps(result, ensure_ascii=False, default=str), flush=True)


if __name__ == '__main__':
    main()
