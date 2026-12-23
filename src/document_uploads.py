"""Local upload receipts and candidate build tasks; never auto-publish or call a cloud model."""
import json
import re
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .build_mineru_release import parser_signature
from .document_formats import DocumentError, MAX_FILE_BYTES, SUPPORTED_FORMATS, inspect_file
from .ingestion_store import JobConflict
from .release_files import exclusive_file, write_json
from .release_integrity import validate_release

UPLOAD_NAMESPACE = 'web-ingestion'


class SubmitUploads(BaseModel):
    model_config = ConfigDict(extra='forbid')
    receipt_ids: list[str] = Field(min_length=1, max_length=20)


class IndexRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    allow_cloud: bool = False


class ProbeRequest(IndexRequest):
    question: str = Field(min_length=1, max_length=1200)
    request_id: UUID


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    probe_id: str
    reviewed: bool = False
    request_id: UUID


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    release: str
    expected: dict[str, str]
    request_id: UUID


class ForkRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID


def upload_document(path, name, info):
    digest = sha256(path.read_bytes()).hexdigest()
    return {'source': path.name, 'doc_id': digest, 'document_id': digest, 'source_file': path.name,
        'original_filename': name, 'document_title': Path(name).stem, 'document_type': 'uploaded_document',
        'source_sha256': digest, 'raw_group': 'uploads', 'version': 1, 'policy_version': None,
        'version_status': 'unknown', 'effective_status': 'unknown', 'applicable_cohort': None,
        'issue_date': None, 'effective_status_note': '用户上传资料，版本及有效性尚未确认。',
        'attachment_status': {'status': 'unknown', 'missing': []}, 'issues': [], **info}


class UploadService:
    def __init__(self, root, corpus, store):
        self.root, self.corpus, self.store = Path(root), corpus, store
        self.directory = self.root / 'data/raw/uploads'
        self.receipts = self.directory / '.receipts'
        self.receipts.mkdir(parents=True, exist_ok=True)

    def current(self):
        from .web_corpus import active_web_corpus
        return active_web_corpus(self.root) if (self.root / 'knowledge_base/web_corpus.json').exists() else self.corpus

    def workflow(self):
        from .release_workflow import ReleaseWorkflow
        return ReleaseWorkflow(self.root, self.store, self.current)

    def receipt(self, identifier):
        if not re.fullmatch('[a-f0-9]{32}', identifier):
            raise KeyError(identifier)
        path = self.receipts / (identifier + '.json')
        if not path.exists():
            raise KeyError(identifier)
        return json.loads(path.read_text(encoding='utf-8'))

    async def receive(self, request, name):
        if (not name or len(name) > 240 or PureWindowsPath(name).name != name
                or Path(name).name != name or any(ord(char) < 32 for char in name)):
            raise DocumentError('filename', '文件名无效，请使用普通文件名。')
        kind = Path(name).suffix.lower().lstrip('.')
        if kind not in SUPPORTED_FORMATS:
            raise DocumentError('unsupported', '暂不支持此格式，请查看支持的格式列表。')
        identifier = uuid4().hex
        temporary = self.directory / f'.{identifier}.{kind}'
        try:
            size, digest = 0, sha256()
            with temporary.open('xb') as stream:
                async for block in request.stream():
                    size += len(block)
                    if size > MAX_FILE_BYTES:
                        raise DocumentError('limit_exceeded', '文件超过 16 MiB，请拆分后上传。')
                    digest.update(block)
                    stream.write(block)
            info = inspect_file(temporary)
            stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', Path(name).stem).strip('. ')[:80] or 'document'
            destination = self.directory / f'{digest.hexdigest()[:12]}_{stem}.{kind}'
            with exclusive_file(self.directory / '.upload.lock'):
                if destination.exists():
                    if sha256(destination.read_bytes()).hexdigest() != digest.hexdigest():
                        raise DocumentError('integrity', '文件身份冲突，请联系维护者。')
                else:
                    with destination.open('xb') as output:
                        output.write(temporary.read_bytes())
                receipt = {'id': identifier, 'original_name': name, 'state': 'uploaded',
                           'document': upload_document(destination, name, info)}
                write_json(self.receipts / (identifier + '.json'), receipt)
            return {'id': identifier, 'original_name': name, 'state': 'uploaded', 'source_format': kind}
        finally:
            temporary.unlink(missing_ok=True)

    def submit(self, identifiers, *, creation_id=None):
        identifiers = sorted(set(identifiers))
        receipts = [self.receipt(identifier) for identifier in identifiers]
        from .release_workflow import identity
        added = [row['document'] for row in receipts]
        with self.store.allocation_lock():
            current = self.current()
            base = identity(current)
            catalog = current.catalog()
            old = {doc['document_id'] for doc in catalog['documents']}
            from psycopg.types.json import Jsonb
            with self.store.connection() as db:
                previous = db.execute("SELECT * FROM rag_ingestion_jobs WHERE namespace=%s AND stage='build' AND payload->'receipt_ids'=%s AND payload->'base'=%s AND payload->>'creation_id' IS NOT DISTINCT FROM %s",
                                      (self.store.namespace, Jsonb(identifiers), Jsonb(base), creation_id)).fetchone()
            if previous:
                return previous
            if len({doc['document_id'] for doc in added}) != len(added) or any(doc['document_id'] in old for doc in added):
                raise JobConflict('文件内容重复，或已在当前知识库中。')
            versions = [int(path.name[1:]) for path in (self.root / 'knowledge_base/releases').glob('v*')
                        if re.fullmatch(r'v[1-9]\d*', path.name)]
            with self.store.connection() as db:
                versions += [int(row['release'][1:]) for row in db.execute('SELECT DISTINCT release FROM rag_ingestion_jobs')]
            release = 'v' + str(max(versions, default=1) + 1)
            catalog['documents'] += added
            return self.store.submit(release, 'build', {'catalog': catalog,
                'parser_version': parser_signature(catalog), 'receipt_ids': identifiers,
                'purpose': 'user_upload', 'base': base, 'creation_id': creation_id,
                'added_document_ids': [doc['document_id'] for doc in added]})

    def rebase(self, identifier, creation_id=None):
        job = self.store.get(identifier)
        if job['stage'] != 'build' or job['payload'].get('purpose') != 'user_upload':
            raise JobConflict('此版本不能合并。')
        return self.submit(job['payload']['receipt_ids'], creation_id=creation_id)

    def public(self, job):
        result = {key: value for key, value in job.items() if key not in {'payload', 'owner'}}
        result.update(base=job['payload'].get('base'), purpose=job['payload'].get('purpose'))
        result['added_document_ids'] = job['payload'].get('added_document_ids', [])
        if job['stage'] == 'probe':
            result['question'] = job['payload'].get('question')
        return result

    def preview(self, identifier):
        job = self.store.get(identifier)
        if job['state'] != 'succeeded':
            raise JobConflict('任务尚未完成解析。')
        corpus, manifest = validate_release(self.root, job['release'])
        chunks = corpus.chunks()
        uploaded = {doc['document_id'] for doc in job['payload']['catalog']['documents'] if doc.get('raw_group') == 'uploads'}
        documents = []
        for doc in corpus.catalog()['documents']:
            if doc['document_id'] not in uploaded:
                continue
            selected = [chunk for chunk in chunks if chunk['document_id'] == doc['document_id']]
            documents.append({'name': doc.get('original_filename', doc['source_file']),
                'source_format': doc.get('source_format', 'pdf'), 'warnings': doc.get('parsing_warnings', []),
                'text': '\n\n'.join(chunk['text'] for chunk in selected)[:8000],
                'locations': [locator for chunk in selected for locator in chunk.get('source_locators', [])][:30]})
        return {'release': job['release'], 'documents': documents, 'indexed': manifest['indexed'],
                'notice': '解析预览；候选版本尚未加入正在使用的知识库。'}


def install_upload_routes(app, service=None):
    @app.get('/api/ingestion/config')
    def config():
        return {'enabled': service is not None, 'formats': sorted(SUPPORTED_FORMATS),
                'max_bytes': MAX_FILE_BYTES, 'max_files': 20}

    def require_service():
        if service is None:
            raise HTTPException(403, '此入口未开放资料上传。')
        return service

    @app.post('/api/ingestion/files', status_code=201)
    async def upload(request: Request, filename: str):
        current = require_service()
        try:
            return await current.receive(request, filename)
        except DocumentError as error:
            raise HTTPException(422, str(error)) from None

    @app.post('/api/ingestion/jobs', status_code=202)
    def submit(body: SubmitUploads):
        current = require_service()
        try:
            return current.public(current.submit(body.receipt_ids))
        except KeyError:
            raise HTTPException(404, '上传记录不存在。') from None
        except JobConflict as error:
            raise HTTPException(409, str(error)) from None

    @app.get('/api/ingestion/jobs')
    def jobs():
        current = require_service()
        return {'jobs': [current.public(row) for row in current.store.list()]}

    @app.get('/api/ingestion/jobs/{identifier}/preview')
    def preview(identifier: str):
        current = require_service()
        try:
            return current.preview(identifier)
        except KeyError:
            raise HTTPException(404, '任务不存在。') from None
        except JobConflict as error:
            raise HTTPException(409, str(error)) from None

    def operation(action):
        current = require_service()
        try:
            return action(current)
        except KeyError:
            raise HTTPException(404, '任务不存在。') from None
        except JobConflict as error:
            raise HTTPException(409, str(error)) from None
        except (ValueError, FileNotFoundError):
            raise HTTPException(409, '版本状态不满足操作条件：请刷新，核对基线、索引和试问答结果。') from None

    @app.get('/api/ingestion/status')
    def status():
        return operation(lambda current: current.workflow().status())

    @app.post('/api/ingestion/jobs/{identifier}/index', status_code=202)
    def index(identifier: str, body: IndexRequest):
        return operation(lambda current: current.public(current.workflow().index(identifier, body.allow_cloud)))

    @app.post('/api/ingestion/jobs/{identifier}/probe', status_code=202)
    def probe(identifier: str, body: ProbeRequest):
        return operation(lambda current: current.public(current.workflow().probe(
            identifier, body.question.strip(), str(body.request_id), body.allow_cloud)))

    @app.post('/api/ingestion/jobs/{identifier}/publish', status_code=202)
    def publish(identifier: str, body: PublishRequest):
        return operation(lambda current: current.public(current.workflow().request_publish(identifier, body.probe_id, body.reviewed, str(body.request_id))))

    @app.post('/api/ingestion/jobs/{identifier}/rebase', status_code=202)
    def rebase(identifier: str):
        return operation(lambda current: current.public(current.rebase(identifier)))

    @app.post('/api/ingestion/jobs/{identifier}/fork', status_code=202)
    def fork(identifier: str, body: ForkRequest):
        return operation(lambda current: current.public(current.rebase(identifier, str(body.request_id))))

    @app.post('/api/ingestion/jobs/{identifier}/retry-build', status_code=202)
    def retry_build(identifier: str):
        def retry(current):
            current.store.retry_build(identifier)
            return current.public(current.store.get(identifier))
        return operation(retry)

    @app.post('/api/ingestion/jobs/{identifier}/cancel', status_code=202)
    def cancel(identifier: str):
        def cancel_job(current):
            current.store.cancel(identifier)
            return current.public(current.store.get(identifier))
        return operation(cancel_job)

    @app.post('/api/ingestion/rollback', status_code=202)
    def rollback(body: RollbackRequest):
        return operation(lambda current: current.public(current.workflow().request_rollback(body.release, body.expected, str(body.request_id))))
