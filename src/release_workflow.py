"""Candidate lineage and explicit publication gates around immutable releases."""
import json
from pathlib import Path

from .embedding import EmbeddingProfile
from .ingestion_store import JobConflict
from .release_integrity import validate_release


def identity(corpus):
    return {'release': corpus.directory.name, 'corpus_sha256': corpus.fingerprint}


def publication_history(root):
    directory = Path(root) / 'knowledge_base/publications'
    return [json.loads(path.read_text(encoding='utf-8')) for path in sorted(directory.glob('*.json'))]


class ReleaseWorkflow:
    def __init__(self, root, store, current):
        self.root, self.store, self.current = Path(root), store, current

    def candidate(self, identifier):
        job = self.store.get(identifier)
        if job['stage'] != 'build' or job['state'] != 'succeeded':
            raise JobConflict('请先完成候选版本解析。')
        if job['payload'].get('purpose') != 'user_upload':
            raise JobConflict('此版本是历史或实验产物，不能通过网页发布。')
        corpus, manifest = validate_release(self.root, job['release'])
        return job, corpus, manifest

    def baseline_check(self, job):
        if job['payload'].get('base') != identity(self.current()):
            raise JobConflict('正在使用的版本已变化，请先合并到当前版本重新解析，避免遗漏其他批次的资料。')

    def index(self, identifier, allow_cloud):
        if not allow_cloud:
            raise JobConflict('建立索引会发送文档文本到已配置的云端向量模型，请明确选择允许。')
        job, corpus, _ = self.candidate(identifier)
        self.baseline_check(job)
        base = self.current()
        return self.store.submit(job['release'], 'index', {
            'corpus_sha256': corpus.fingerprint, 'embedding_profile': EmbeddingProfile().fingerprint,
            'reuse_release': base.directory.name, 'reuse_fingerprint': base.fingerprint})

    def probe(self, identifier, question, request_id, allow_cloud):
        if not question.strip() or len(question) > 1200:
            raise JobConflict('请填写 1 至 1200 字的问题。')
        if not allow_cloud:
            raise JobConflict('试问答会调用已配置的云端模型，请明确选择允许。')
        job, corpus, _ = self.candidate(identifier)
        validate_release(self.root, job['release'], require_index=True)
        return self.store.submit(job['release'], 'probe', {
            'corpus_sha256': corpus.fingerprint, 'question': question,
            'build_job_id': identifier}, operation_key=request_id)

    def publish(self, identifier, probe_id, reviewed):
        if not reviewed:
            raise JobConflict('请先核对解析结果、试问答与引用，再确认启用。')
        with self.store.allocation_lock():
            job, corpus, _ = self.candidate(identifier)
            if identity(self.current()) == identity(corpus):
                matching = [entry for entry in publication_history(self.root)
                            if entry['target'] == identity(corpus) and (entry.get('review') or {}).get('probe_id') == probe_id]
                if matching:
                    return {'release': job['release'], 'changed': False, 'reconciled': True}
            self.baseline_check(job)
            probe = self.store.get(probe_id)
            result = (probe.get('result') or {}).get('answer') or {}
            if (probe['stage'] != 'probe' or probe['release'] != job['release']
                    or probe['state'] != 'succeeded' or probe['payload'].get('corpus_sha256') != corpus.fingerprint
                    or result.get('failure') or not self.new_source_cited(job, result)):
                raise JobConflict('需要同一候选版本的一次成功试问答和有效引用。')
            from .activate_corpus import activate
            return activate(self.root, job['release'], expect_current=job['payload']['base']['release'],
                            review={'build_job_id': identifier, 'probe_id': probe_id, 'reviewed': True},
                            expect_fingerprint=job['payload']['base']['corpus_sha256'])

    def request_publish(self, identifier, probe_id, reviewed, request_id):
        job, corpus, _ = self.candidate(identifier)
        if not reviewed:
            raise JobConflict('请核对原件、解析结果、试问答与引用后确认。')
        self.baseline_check(job)
        probe = self.store.get(probe_id)
        answer = (probe.get('result') or {}).get('answer') or {}
        if (probe['stage'] != 'probe' or probe['release'] != job['release'] or probe['state'] != 'succeeded'
                or probe['payload'].get('corpus_sha256') != corpus.fingerprint or answer.get('failure') or not self.new_source_cited(job, answer)):
            raise JobConflict('需要同一版本的一次成功试问答，并引用本批新增资料。')
        return self.store.submit(job['release'], 'publish', {
            'build_job_id': identifier, 'probe_id': probe_id, 'reviewed': reviewed}, operation_key=request_id)

    def request_rollback(self, target, expected, request_id):
        if identity(self.current()) != expected:
            raise JobConflict('正在使用的版本已变化，请刷新。')
        return self.store.submit(target, 'rollback', {'expected': expected}, operation_key=request_id)

    @staticmethod
    def new_source_cited(job, answer):
        added = set(job['payload']['added_document_ids'])
        return any(citation.get('document_id') in added for citation in answer.get('citations', []))

    def rollback(self, target, expected):
        history = publication_history(self.root)
        allowed = {entry['previous']['release'] for entry in history}
        allowed |= {entry['target']['release'] for entry in history if entry['state'] == 'committed'}
        if target not in allowed:
            raise JobConflict('只能回退到已发布记录中的版本。')
        with self.store.allocation_lock():
            if identity(self.current()) != expected:
                raise JobConflict('正在使用的版本已变化，请刷新后重新选择回退。')
            from .activate_corpus import activate
            return activate(self.root, target, expect_current=expected['release'],
                            expect_fingerprint=expected['corpus_sha256'], review={'action': 'rollback'})

    def status(self):
        current = identity(self.current())
        history = publication_history(self.root)
        versions = {entry['previous']['release'] for entry in history}
        versions |= {entry['target']['release'] for entry in history if entry['state'] == 'committed'}
        return {'active': current, 'rollback_versions': sorted(versions - {current['release']}),
                'worker': self.store.worker_status()}
