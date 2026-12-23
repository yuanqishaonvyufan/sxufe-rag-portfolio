"""Reuse unchanged embedding inputs from a verified, read-only project index."""
import unicodedata

from .embedding import EmbeddingProfile
from .milvus_store import MilvusVectorStore, StoreSettings, checked_unit_vector
from .release_integrity import validate_release
from .vector_search import embedding_text


def embedding_input(chunk):
    # Must match EmbeddingProfile.preprocessing, not question or answer similarity.
    return unicodedata.normalize('NFC', embedding_text(chunk)).strip()


def reuse_vectors(root, release, client, types, *, expected_fingerprint=None):
    corpus, _ = validate_release(root, release, require_index=True)
    if expected_fingerprint and corpus.fingerprint != expected_fingerprint:
        raise ValueError('Reuse source changed after task submission')
    profile = EmbeddingProfile()
    source = MilvusVectorStore(client, types, StoreSettings(collection_name=corpus.collection,
                              profile=profile, corpus_sha256=corpus.fingerprint))
    source.open_readonly()
    chunks = corpus.chunks()
    vectors = {}
    for start in range(0, len(chunks), 128):
        originals = {chunk['chunk_id']: chunk for chunk in chunks[start:start + 128]}
        rows = client.get(collection_name=corpus.collection, ids=list(originals),
                          output_fields=['chunk_id', 'payload', 'vector'], timeout=15)
        if len(rows) != len(originals) or {row['chunk_id'] for row in rows} != originals.keys():
            raise ValueError('Reuse source index is incomplete')
        for row in rows:
            original = originals[row['chunk_id']]
            if row['payload'] != original:
                raise ValueError('Reuse source payload differs from the immutable corpus')
            vectors.setdefault(embedding_input(original), checked_unit_vector(row['vector'], profile.dimension))
    return vectors


def assemble_vectors(chunks, reusable, embed):
    inputs = [embedding_input(chunk) for chunk in chunks]
    missing = list(dict.fromkeys(text for text in inputs if text not in reusable))
    generated = embed(missing) if missing else []
    if len(generated) != len(missing):
        raise ValueError('Embedding count does not match changed inputs')
    available = {**reusable, **dict(zip(missing, generated, strict=True))}
    reused = sum(text in reusable for text in inputs)
    return [available[text] for text in inputs], {'reused_chunks': reused,
        'embedded_chunks': len(inputs) - reused, 'unique_embedding_inputs': len(missing)}
