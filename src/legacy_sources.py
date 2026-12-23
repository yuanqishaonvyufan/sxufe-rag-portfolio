"""Read-only source archive for genuine pre-release citations, without activating old corpora."""
import json
from hashlib import sha256
from pathlib import Path

from .citation_generator import citation_matches_source
from .milvus_store import corpus_fingerprint
from .release_files import write_json
from .web_corpus import WebCorpus


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def register(root, results):
    from .release_integrity import validated_documents
    root=Path(root)
    corpus=WebCorpus.baseline(root)
    chunks=corpus.chunks();by_id={row['chunk_id']:row for row in chunks}
    catalog=corpus.catalog();documents={row['document_id']:row for row in validated_documents(root,catalog)}
    marker=root/'knowledge_base/legacy_source_archive.json'
    allowed=set()
    if marker.exists():
        existing=read(root)
        if existing is None:raise ValueError('Existing source archive changed; refusing to replace its identity')
        allowed.update(existing['chunk_ids'])
    for result in results:
        for cite in (result or {}).get('citations',[]):
            chunk=by_id.get(cite.get('chunk_id'))
            if chunk is not None:
                try:matches=citation_matches_source(cite,chunk)
                except (KeyError,TypeError,ValueError):matches=False
                if matches:allowed.add(chunk['chunk_id'])
    if not allowed:raise ValueError('No authentic historical citations match the original corpus')
    document_ids={by_id[identifier]['document_id'] for identifier in allowed}
    record={'schema':'legacy-source-archive-v1','chunks_sha256':digest(corpus.directory/'chunks.jsonl'),
        'catalog_sha256':digest(corpus.directory/'document_catalog.json'),'corpus_sha256':corpus_fingerprint(chunks),
        'chunk_ids':sorted(allowed),'sources':{identifier:documents[identifier]['source_sha256'] for identifier in sorted(document_ids)},
        'basis':'Stored historical citations matched by exact original source, offsets and metadata; not a new publication'}
    write_json(marker,record)
    return {'archived_chunks':len(allowed),'archived_documents':len(document_ids),'active_pointer_changed':False,'model_calls':0}


def read(root):
    root=Path(root);corpus=WebCorpus.baseline(root)
    marker=corpus.directory/'legacy_source_archive.json'
    if not marker.exists():return None
    try:
        record=json.loads(marker.read_text(encoding='utf-8'))
        if (record['schema']!='legacy-source-archive-v1'
            or digest(corpus.directory/'chunks.jsonl')!=record['chunks_sha256']
            or digest(corpus.directory/'document_catalog.json')!=record['catalog_sha256']):return None
        corpus=WebCorpus(root,corpus.directory,corpus.collection,record['corpus_sha256'])
        chunks={row['chunk_id']:row for row in corpus.chunks()}
        allowed=set(record['chunk_ids'])
        if not allowed or not allowed<=chunks.keys():return None
        if {chunks[identifier]['document_id'] for identifier in allowed}!=set(record['sources']):return None
        documents={row['document_id']:row for row in corpus.catalog()['documents']}
        if any(documents[identifier]['source_sha256']!=fingerprint or digest(corpus.source_path(documents[identifier]))!=fingerprint
               for identifier,fingerprint in record['sources'].items()):return None
        return {'corpus':corpus,'chunk_ids':allowed,'document_ids':set(record['sources'])}
    except (OSError,ValueError,TypeError,KeyError):return None


def main():
    from .postgres_store import PostgresConversationStore, configured_dsn
    root=Path(__file__).resolve().parents[1]
    store=PostgresConversationStore(configured_dsn())
    with store.connection() as db:
        results=[row['result'] for row in db.execute('SELECT result FROM rag_messages WHERE namespace=%s AND result IS NOT NULL',(store.namespace,))]
    print(json.dumps(register(root,results)),flush=True)


if __name__=='__main__':main()
