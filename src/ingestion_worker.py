"""A separate, single-concurrency worker; no parser models in the Web process."""
import json
from contextlib import contextmanager
from threading import Event, Thread
from time import perf_counter
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .build_mineru_release import build, parser_signature
from .embedding import EmbeddingProfile
from .mineru_parser import PARSER_VERSION, MinerUSettings
from .release_integrity import validate_release


def project_key(root):
    return sha256(str(Path(root).resolve()).casefold().encode()).hexdigest()


@contextmanager
def heartbeat(store, owner, identifier):
    stop = Event()
    def beat():
        while not stop.wait(5):
            try:
                store.heartbeat(owner, job_id=identifier, state='running')
            except Exception:
                # Observational only: a timestamp never replaces the live session lock.
                return
    store.heartbeat(owner, job_id=identifier, state='running')
    thread = Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=6)


def run_once(root, store):
    root = Path(root)
    with store.worker_lock(project_key(root)) as lock:
        store.recover_interrupted()
        owner = uuid4().hex
        job = store.claim(owner)
        if job is None:
            store.heartbeat(owner)
            return None

        started, last, phases = perf_counter(), perf_counter(), {}
        previous_phase = 'validating'

        def progress(event):
            nonlocal last, previous_phase
            # Detect a lost DB session before another expensive operation.
            lock.execute('SELECT 1')
            now = perf_counter()
            phases[previous_phase] = round(phases.get(previous_phase, 0) + (now - last) * 1000, 2)
            previous_phase, last = event['phase'], now
            store.progress(job['id'], owner, {**event, 'elapsed_ms': round((now-started)*1000, 2), 'phase_ms': phases})

        try:
            payload = job['payload']
            digest = sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
            if digest != job['request_sha256']:
                raise ValueError('Immutable task request fingerprint mismatch')
            progress({'phase': 'validating'})
            with heartbeat(store, owner, job['id']):
                result = execute(root, job, progress, store)
            progress({'phase': 'complete'})
            result['operation_ms'] = round((perf_counter()-started)*1000, 2)
            result['phase_ms'] = phases
            store.finish(job['id'], owner, result=result)
        except Exception as error:
            # Do not persist vendor errors, SQL, prompts, or credentials.
            store.finish(job['id'], owner, error_code=getattr(error, 'code', type(error).__name__))
        store.heartbeat(owner)
        return store.get(job['id'])


def execute(root, job, progress, store=None):
    payload = job['payload']
    if job['stage'] in {'publish', 'rollback'}:
        from .release_workflow import ReleaseWorkflow
        from .web_corpus import active_web_corpus
        workflow = ReleaseWorkflow(root, store, lambda: active_web_corpus(root))
        progress({'phase': job['stage']})
        if job['stage'] == 'publish':
            return workflow.publish(payload['build_job_id'], payload['probe_id'], payload['reviewed'])
        return workflow.rollback(job['release'], payload['expected'])
    if job['stage'] == 'build':
        if payload['parser_version'] != parser_signature(payload['catalog']):
            raise ValueError('Parser version changed since submission')
        result = build(root, job['release'], MinerUSettings.from_environment(root),
                       catalog=payload['catalog'], resume=True, progress=progress)
        from .release_files import write_json
        write_json(root / 'knowledge_base/releases' / job['release'] / 'candidate.json', {
            key: payload[key] for key in ('purpose', 'base', 'added_document_ids') if key in payload})
        return result
    corpus, _ = validate_release(root, job['release'], require_index=job['stage'] == 'probe')
    if payload.get('corpus_sha256') != corpus.fingerprint:
        raise ValueError('Task does not match the prepared corpus')
    if job['stage'] == 'index':
        if payload.get('embedding_profile') != EmbeddingProfile().fingerprint:
            raise ValueError('Index request does not match the embedding profile')
        from .index_mineru_release import index
        return index(root, job['release'], progress=progress,
                     reuse_release=payload.get('reuse_release'), reuse_fingerprint=payload.get('reuse_fingerprint'))
    if job['stage'] == 'probe':
        from .web_rag import LiveRAG
        progress({'phase': 'question_answering'})
        engine = LiveRAG(root, root / 'outputs/ingestion_probes/events.jsonl', corpus=corpus, log_questions=False)
        try:
            from .generation_budget import configured_budget, budgeted_answer
            answer = budgeted_answer(configured_budget(), 'probe-'+job['id'], engine, payload['question'], [])
            return {'answer': answer, 'release': job['release'], 'corpus_sha256': corpus.fingerprint}
        finally:
            engine.close()
    raise ValueError('Unknown stage; refusing to perform another operation')
