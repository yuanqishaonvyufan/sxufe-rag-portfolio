"""Build a checkpointed parser release without changing the active index or pointer."""
import argparse
import copy
import json
from hashlib import sha256
from pathlib import Path

from .mineru_parser import PARSER_VERSION, MinerUSettings, parse_local, mineru_chunks
from .milvus_store import corpus_fingerprint
from .release_files import exclusive_file, write_json, write_text
from .release_integrity import json_lines, release_directory, validated_documents, validate_release
from .web_corpus import active_web_corpus
from .document_parser import DOCUMENT_ADAPTER_VERSION, parse_non_pdf, native_chunks


def request_fingerprint(catalog):
    payload = {'catalog': catalog, 'parser_version': parser_signature(catalog)}
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def parser_signature(catalog):
    return PARSER_VERSION if all(Path(doc['source_file']).suffix.lower() == '.pdf'
                                for doc in catalog['documents']) else PARSER_VERSION + ':' + DOCUMENT_ADAPTER_VERSION


def native_checkpoint(directory, document, path, settings):
    digest = document['source_sha256']
    units_path = directory / (digest + '.units.jsonl')
    checkpoint = directory / (digest + '.checkpoint.json')
    if checkpoint.exists():
        record = json.loads(checkpoint.read_text(encoding='utf-8'))
        if sha256(units_path.read_bytes()).hexdigest() != record['units_sha256']:
            raise ValueError('Native source checkpoint integrity mismatch')
        units, warnings = json_lines(units_path), record['warnings']
    else:
        units, warnings, cache = parse_non_pdf(path, settings, document['source_format'])
        units = [{**item, 'source_sha256': digest} for item in units]
        write_text(units_path, ''.join(json.dumps(item, ensure_ascii=False) + '\n' for item in units))
        write_json(checkpoint, {'units_sha256': sha256(units_path.read_bytes()).hexdigest(),
                               'warnings': warnings, 'cache': cache})
    document.update(unit_count=len(units), parsing_warnings=warnings,
                    parsing={'parser': DOCUMENT_ADAPTER_VERSION, 'status': 'partial' if warnings else 'complete'})
    return native_chunks(units, document)


def emit(progress, **event):
    if progress:
        progress(event)


def document_checkpoint(directory, document, parse, progress):
    digest = document['source_sha256']
    pages_path = directory / (digest + '.pages.jsonl')
    checkpoint = directory / (digest + '.checkpoint.json')
    if checkpoint.exists():
        record = json.loads(checkpoint.read_text(encoding='utf-8'))
        if sha256(pages_path.read_bytes()).hexdigest() != record['pages_sha256']:
            raise ValueError('Document checkpoint integrity mismatch')
        pages = json_lines(pages_path)
        cache = record['cache']
    else:
        emit(progress, phase='parsing', document_id=document['document_id'])
        pages, cache = parse()
        if not pages or any(page['source_sha256'] != digest for page in pages) or len(pages) != document['page_count']:
            raise ValueError('Source fingerprint/page count mismatch')
        write_text(pages_path, ''.join(json.dumps(page, ensure_ascii=False) + '\n' for page in pages))
        write_json(checkpoint, {'pages_sha256': sha256(pages_path.read_bytes()).hexdigest(), 'cache': str(cache)})
    document['parsing'] = {'parser': 'mineru', 'adapter_version': PARSER_VERSION,
                           'tier': 'basic', 'page_count': len(pages), 'cache': str(cache)}
    return mineru_chunks(pages, document)


def build(root, release, settings, catalog_path=None, *, resume=False, progress=None, catalog=None):
    root = Path(root)
    directory = release_directory(root, release)
    corpus = active_web_corpus(root)
    if catalog is None:
        catalog = json.loads(Path(catalog_path).read_text(encoding='utf-8')) if catalog_path else corpus.catalog()
    catalog = copy.deepcopy(catalog)
    validated_documents(root, catalog)
    request_sha = request_fingerprint(catalog)
    with exclusive_file(root / 'outputs/release_locks' / (release + '.lock')):
        if directory.exists():
            if not resume:
                raise FileExistsError('Release exists; use explicit resume for an interrupted local build')
            saved = json.loads((directory / 'build_request.json').read_text(encoding='utf-8'))
            if saved['request_sha256'] != request_sha:
                raise ValueError('Cannot resume with different metadata or parser version')
            if (directory / 'manifest.json').exists():
                _, manifest = validate_release(root, release)
                return manifest
        else:
            directory.mkdir(parents=True, exist_ok=False)
            write_json(directory / 'build_request.json', {'request_sha256': request_sha, 'parser_version': parser_signature(catalog)})
        all_chunks = []
        documents = catalog['documents']
        for position, doc in enumerate(documents, 1):
            path = corpus.source_path(doc)
            kind = path.suffix.lower().lstrip('.')
            if kind == 'pdf':
                chunks = document_checkpoint(directory, doc, lambda: parse_local(path, settings), progress)
            else:
                doc['source_format'] = kind
                emit(progress, phase='parsing', document_id=doc['document_id'], completed=position - 1, total=len(documents))
                chunks = native_checkpoint(directory, doc, path, settings)
            all_chunks.extend(chunks)
            emit(progress, phase='parsed', document_id=doc['document_id'], completed=position, total=len(documents))
        validated_documents(root, catalog)
        catalog['parsing_release'] = release
        write_json(directory / 'document_catalog.json', catalog)
        write_text(directory / 'chunks.jsonl', ''.join(json.dumps(chunk, ensure_ascii=False) + '\n' for chunk in all_chunks))
        manifest = {'release': release, 'corpus_sha256': corpus_fingerprint(all_chunks),
                    'documents': len(documents), 'chunks': len(all_chunks), 'indexed': False,
                    'parser_version': parser_signature(catalog), 'build_request_sha256': request_sha,
                    'parsing_warnings': {doc['source_file']: doc['parsing_warnings']
                                         for doc in documents if doc.get('parsing_warnings')}}
        validate_release(root, release, manifest=manifest)
        write_json(directory / 'manifest.json', manifest)
        emit(progress, phase='built', completed=len(documents), total=len(documents))
        return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', required=True)
    parser.add_argument('--catalog', type=Path, help='Reviewed catalog including existing and new documents')
    parser.add_argument('--resume', action='store_true', help='Reuse verified local checkpoints; never retry unknown MinerU attempts')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    result = build(root, args.release, MinerUSettings.from_environment(root), args.catalog, resume=args.resume,
                   progress=lambda event: print(json.dumps(event), flush=True))
    print(json.dumps(result), flush=True)
