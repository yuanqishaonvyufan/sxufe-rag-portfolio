"""Immutable request snapshots; a publication cannot switch a question midway."""
from collections import Counter, OrderedDict
from threading import Lock

from .web_corpus import active_web_corpus, release_corpus
from .web_rag import LiveRAG
from .release_workflow import publication_history


class RuntimeSnapshot:
    def __init__(self, root, output, corpus, *, engine=None, trial=None, production=False):
        self.corpus = corpus
        self.rag = engine or LiveRAG(root, output / 'api_events.jsonl', corpus=corpus, log_questions=not production)
        self.chunks = corpus.chunks()
        self.original_catalog = corpus.catalog()
        counts = Counter(chunk['document_id'] for chunk in self.chunks)
        if set(counts) != {doc['document_id'] for doc in self.original_catalog['documents']}:
            raise ValueError('Web corpus and catalogue contain different documents')
        self.paths, self.documents = {}, []
        for doc in self.original_catalog['documents']:
            path = corpus.source_path(doc)
            self.paths[doc['document_id']] = path
            safe = {key: doc.get(key) for key in (
                'document_id', 'source_file', 'document_title', 'document_type', 'source_sha256',
                'policy_version', 'issue_date', 'effective_status', 'effective_status_note',
                'applicable_cohort', 'page_count', 'version_status', 'attachment_status', 'issues')}
            kind = path.suffix.lower().lstrip('.')
            available = trial is None or doc.get('trial_pdf_allowed', True)
            safe.update(chunk_count=counts[doc['document_id']], file_type=kind.upper(), source_format=kind,
                ingestion_status='已入库', unit_count=doc.get('unit_count'), pdf_available=kind == 'pdf' and available,
                source_available=available, last_recorded_update=doc.get('saved_on'),
                update_basis='本地保存记录' if doc.get('saved_on') else None)
            self.documents.append(safe)
        self.by_id = {doc['document_id']: doc for doc in self.documents}
        self.by_chunk = {chunk['chunk_id']: chunk for chunk in self.chunks}


class RuntimeRegistry:
    def __init__(self, root, output, initial, *, follow_active=False, trial=None, production=False):
        self.root, self.output, self.initial = root, output, initial
        self.follow_active, self.trial, self.production = follow_active, trial, production
        self._snapshots = OrderedDict({initial.corpus.directory.name: initial})
        self._lock = Lock()

    def load(self, corpus):
        key = corpus.directory.name
        with self._lock:
            if key not in self._snapshots:
                self._snapshots[key] = RuntimeSnapshot(self.root, self.output, corpus,
                    trial=self.trial, production=self.production)
            snapshot = self._snapshots[key]
            if snapshot.corpus.fingerprint != corpus.fingerprint:
                raise ValueError('Immutable release identity changed')
            self._snapshots.move_to_end(key)
            while len(self._snapshots) > 3:
                self._snapshots.popitem(last=False)
            return snapshot

    def current(self):
        return self.load(active_web_corpus(self.root)) if self.follow_active else self.initial

    def published(self):
        """Only versions actually published; never expose arbitrary candidate files."""
        if self.trial or not self.follow_active:
            return []
        pointers = {}
        for entry in publication_history(self.root):
            pointers[entry['previous']['release']] = entry['previous']
            if entry['state'] == 'committed':
                pointers[entry['target']['release']] = entry['target']
        return [self.load(release_corpus(self.root, row['release'], row['corpus_sha256']))
                for row in pointers.values() if row.get('corpus_sha256')]

    def document(self, current, identifier):
        if identifier in current.by_id:
            return current
        return next((snapshot for snapshot in self.published() if identifier in snapshot.by_id), None) or self.legacy(identifier,'document_ids') or current

    def chunk(self, current, identifier):
        if identifier in current.by_chunk:
            return current
        return next((snapshot for snapshot in self.published() if identifier in snapshot.by_chunk), None) or self.legacy(identifier,'chunk_ids') or current

    def legacy(self, identifier, kind):
        if self.trial or not self.follow_active:return None
        from .legacy_sources import read
        archive=read(self.root)
        return self.load(archive['corpus']) if archive and identifier in archive[kind] else None
