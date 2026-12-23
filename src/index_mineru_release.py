"""Index a new release once; reuse exact inputs from a read-only previous index."""
import argparse
import json
from pathlib import Path

from .embedding import EmbeddingClient, DashScopeTransport, EmbeddingProfile, JsonCallLog
from .embedding_reuse import assemble_vectors, reuse_vectors
from .milvus_store import MilvusVectorStore, StoreSettings, connect_milvus
from .release_files import exclusive_file, write_json
from .release_integrity import validate_release, validate_index_payloads, release_directory
from .web_rag import load_api_key


def index(root, release, *, progress=None, reuse_release=None, reuse_fingerprint=None):
    root = Path(root)
    release_directory(root, release)
    with exclusive_file(root / 'outputs/release_locks' / (release + '.lock')):
        corpus, manifest = validate_release(root, release)
        if manifest.get('indexed') or (corpus.directory / 'index_started.json').exists():
            raise FileExistsError('Index exists or an attempt is unknown; never replay embedding or index writes')
        chunks = corpus.chunks()
        from .embedding_reuse import embedding_input
        if any(len(embedding_input(chunk).encode('utf-8')) > 8000 for chunk in chunks):
            raise ValueError('Embedding input exceeds configured byte limit')
        client, types = connect_milvus(approved=True)
        try:
            store = MilvusVectorStore(client, types, StoreSettings(collection_name=corpus.collection,
                profile=EmbeddingProfile(), corpus_sha256=corpus.fingerprint))
            if client.has_collection(collection_name=corpus.collection):
                raise FileExistsError('Collection exists; cannot create, overwrite or resume writes')
            reusable = reuse_vectors(root, reuse_release, client, types,
                expected_fingerprint=reuse_fingerprint) if reuse_release else {}
            marker = corpus.directory / 'index_started.json'
            with marker.open('x', encoding='utf-8') as stream:
                json.dump({'collection': corpus.collection, 'automatic_retry': False}, stream)
            events = []
            def embed(texts):
                if progress:
                    progress({'phase': 'embedding', 'total': len(texts)})
                from dashscope import TextEmbedding
                transport = DashScopeTransport(TextEmbedding, load_api_key(root), authorized=True,
                    on_usage=lambda tokens: events.append({'tokens': tokens}))
                embedding = EmbeddingClient(transport, log=JsonCallLog(corpus.directory / 'embedding_events.jsonl'))
                return embedding.embed_documents(texts)
            vectors, reuse = assemble_vectors(chunks, reusable, embed)
            write_json(corpus.directory / 'vectors.json', vectors)
            if progress:
                progress({'phase': 'indexing', 'total': len(chunks), **reuse})
            store.create_new()
            store.insert(chunks, vectors)
            store.open_readonly()
            validate_index_payloads(store, chunks)
            manifest.update(indexed=True, embedding_usage=events, collection=corpus.collection,
                            embedding_profile=EmbeddingProfile().fingerprint,
                            embedding_reuse={'source_release': reuse_release, **reuse})
            write_json(corpus.directory / 'manifest.json', manifest)
            if progress:
                progress({'phase': 'indexed', 'completed': len(chunks), 'total': len(chunks), **reuse})
            return manifest
        finally:
            client.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', required=True)
    parser.add_argument('--reuse-release', help='Read unchanged vectors from a verified old collection; never update it')
    args = parser.parse_args()
    print(json.dumps(index(Path(__file__).resolve().parents[1], args.release,
                           reuse_release=args.reuse_release)), flush=True)
