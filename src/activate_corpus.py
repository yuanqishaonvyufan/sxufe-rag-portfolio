"""Verify and promote an immutable release, preserving the previous pointer."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .embedding import EmbeddingProfile
from .milvus_store import MilvusVectorStore, StoreSettings, connect_milvus
from .release_files import exclusive_file, write_json
from .release_integrity import release_directory, validate_release, validate_index_payloads


def activate(root, release, *, expect_current=None, expect_fingerprint=None, review=None):
    root = Path(root)
    release_directory(root, release)
    with exclusive_file(root / 'outputs/release_locks' / (release + '.lock')):
        corpus, _ = validate_release(root, release, require_index=True)
        client, types = connect_milvus(approved=True)
        store = MilvusVectorStore(client, types, StoreSettings(collection_name=corpus.collection,
            profile=EmbeddingProfile(), corpus_sha256=corpus.fingerprint))
        try:
            store.open_readonly()
            validate_index_payloads(store, corpus.chunks())
        finally:
            client.close()
        pointer = root / 'knowledge_base/web_corpus.json'
        with exclusive_file(root / 'outputs/release_locks/activation.lock'):
            previous = pointer.read_bytes() if pointer.exists() else None
            current = json.loads(previous)['release'] if previous else 'baseline'
            previous_pointer = json.loads(previous) if previous else {'release': 'baseline'}
            if expect_current is not None and current != expect_current:
                raise ValueError('Active release changed; inspect it before another activation')
            if expect_fingerprint is not None and previous_pointer.get('corpus_sha256') != expect_fingerprint:
                raise ValueError('Active fingerprint changed; inspect it before another activation')
            if current == release:
                return {'release': release, 'changed': False}
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
            backup = root / 'outputs/corpus_activation' / f'{stamp}_{uuid4().hex}.previous.json'
            backup.parent.mkdir(parents=True, exist_ok=True)
            with backup.open('xb') as stream:
                stream.write(previous if previous is not None else b'{"release":"baseline"}')
            target = {'release': release, 'corpus_sha256': corpus.fingerprint}
            journal = root / 'knowledge_base/publications' / (stamp + '_' + uuid4().hex + '.json')
            journal.parent.mkdir(parents=True, exist_ok=True)
            event = {'state': 'prepared', 'previous': previous_pointer, 'target': target, 'review': review}
            write_json(journal, event)
            write_json(pointer, target)
            write_json(journal, {**event, 'state': 'committed'})
            return {'release': release, 'changed': True, 'previous_release': current, 'backup': str(backup)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', required=True)
    parser.add_argument('--expect-current', help='Refuse to overwrite a pointer that another operator changed')
    args = parser.parse_args()
    print(json.dumps(activate(Path(__file__).resolve().parents[1], args.release,
                              expect_current=args.expect_current)), flush=True)
