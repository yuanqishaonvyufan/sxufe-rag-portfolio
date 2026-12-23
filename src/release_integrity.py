"""Validate catalog, physical source locations and index payloads before promotion."""
import json
import re
from hashlib import sha256
from pathlib import Path

from pypdf import PdfReader

from .milvus_store import corpus_fingerprint
from .web_corpus import WebCorpus, release_corpus
from .document_formats import inspect_file
from .source_locations import validate_locator


def release_directory(root, release):
    if not isinstance(release, str) or not re.fullmatch(r'v[2-9]|v[1-9]\d+', release):
        raise ValueError('Invalid corpus release')
    return Path(root) / 'knowledge_base/releases' / release


def validated_documents(root, catalog):
    documents = catalog.get('documents')
    if not isinstance(documents, list) or not documents:
        raise ValueError('A release needs a nonempty document catalog')
    seen_ids, seen_paths, seen_digests = set(), set(), set()
    corpus = WebCorpus.baseline(root)
    for doc in documents:
        path = corpus.source_path(doc)
        digest = doc.get('source_sha256')
        document_id = doc.get('document_id')
        if (not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)
                or not isinstance(document_id, str) or not re.fullmatch('[a-f0-9]{64}', document_id)):
            raise ValueError('Invalid document identity')
        if document_id in seen_ids or path in seen_paths or digest in seen_digests:
            raise ValueError('Duplicate document identity or source path')
        if sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Original source fingerprint changed')
        if path.suffix.lower() == '.pdf':
            if type(doc.get('page_count')) is not int or doc['page_count'] < 1:
                raise ValueError('Invalid physical page count')
            reader = PdfReader(path)
            if reader.is_encrypted or len(reader.pages) != doc['page_count']:
                raise ValueError('PDF is encrypted or its actual physical page count differs from the catalog')
        else:
            info = inspect_file(path)
            if doc.get('source_format', info['source_format']) != info['source_format'] or doc.get('page_count') is not None:
                raise ValueError('Native source type mismatch or fictional PDF page count')
        seen_ids.add(document_id)
        seen_paths.add(path)
        seen_digests.add(digest)
    return documents


def json_lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def validate_release(root, release, *, require_index=False, manifest=None):
    directory = release_directory(root, release)
    if manifest is None:
        manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('release') != release:
        raise ValueError('Manifest release does not match its directory')
    corpus = release_corpus(root, release, manifest['corpus_sha256'])
    catalog = corpus.catalog()
    documents = validated_documents(root, catalog)
    chunks = corpus.chunks()
    if not chunks or manifest.get('documents') != len(documents) or manifest.get('chunks') != len(chunks):
        raise ValueError('Release document/chunk counts do not match')
    if len({chunk['chunk_id'] for chunk in chunks}) != len(chunks):
        raise ValueError('Duplicate chunk identity')
    by_document = {doc['document_id']: doc for doc in documents}
    page_maps = {}
    for doc in documents:
        if Path(doc['source_file']).suffix.lower() != '.pdf':
            units = json_lines(directory / (doc['source_sha256'] + '.units.jsonl'))
            if not units or len({item['unit_id'] for item in units}) != len(units) or doc.get('unit_count') != len(units):
                raise ValueError('Native source units are incomplete')
            if any(item.get('source_sha256') != doc['source_sha256'] for item in units):
                raise ValueError('Native unit source fingerprint mismatch')
            for item in units:
                validate_locator(item['locator'])
            page_maps[doc['document_id']] = {item['unit_id']: item for item in units}
            continue
        pages = json_lines(directory / (doc['source_sha256'] + '.pages.jsonl'))
        if [page['pdf_page'] for page in pages] != list(range(1, doc['page_count'] + 1)):
            raise ValueError('Physical pages are incomplete or out of order')
        if any(page.get('source_sha256') != doc['source_sha256'] for page in pages):
            raise ValueError('Page source fingerprint mismatch')
        page_maps[doc['document_id']] = {page['pdf_page']: page['text'] for page in pages}
    covered = set()
    for chunk in chunks:
        doc = by_document.get(chunk.get('document_id'))
        if doc is None or any(chunk.get(field) != doc[field] for field in ('source_file', 'source_sha256')):
            raise ValueError('Chunk is not bound to a catalog source')
        pages = chunk.get('pdf_pages')
        if Path(doc['source_file']).suffix.lower() != '.pdf':
            if pages or chunk.get('source_format') != doc['source_format']:
                raise ValueError('Non-PDF chunks must not claim physical PDF pages')
            units = page_maps[doc['document_id']]
            spans = chunk.get('source_spans') or []
            if not spans or not chunk.get('source_locators'):
                raise ValueError('Native chunk needs source units and locators')
            for span in spans:
                item = units[span['unit_id']]
                a, b, c, d = (span[key] for key in ('char_start', 'char_end', 'chunk_start', 'chunk_end'))
                if (any(type(n) is not int for n in (a, b, c, d)) or not 0 <= a < b <= len(item['text'])
                        or not 0 <= c < d <= len(chunk['text']) or item['text'][a:b] != chunk['text'][c:d]
                        or span['locator'] != item['locator']):
                    raise ValueError('Native source slice or position mismatch')
            expected = []
            for span in spans:
                if span['locator'] not in expected:
                    expected.append(span['locator'])
            if chunk['source_locators'] != expected:
                raise ValueError('Native chunk advertises an unsupported location')
            covered.add(doc['document_id'])
            continue
        if not pages or any(type(page) is not int or page not in page_maps[doc['document_id']] for page in pages):
            raise ValueError('Chunk physical pages are invalid')
        spans = chunk.get('source_spans')
        if not spans or sorted({span['pdf_page'] for span in spans}) != sorted(set(pages)):
            raise ValueError('Chunk page list and source spans disagree')
        for span in spans:
            page = page_maps[doc['document_id']][span['pdf_page']]
            start, end = span['char_start'], span['char_end']
            left, right = span['chunk_start'], span['chunk_end']
            if (any(type(n) is not int for n in (start, end, left, right))
                    or not 0 <= start < end <= len(page) or not 0 <= left < right <= len(chunk['text'])
                    or page[start:end] != chunk['text'][left:right]):
                raise ValueError('Source span no longer matches original page text')
        covered.add(doc['document_id'])
    if covered != by_document.keys():
        raise ValueError('A catalog document has no indexed chunks')
    if require_index and (manifest.get('indexed') is not True or manifest.get('collection') != corpus.collection):
        raise ValueError('Release does not have a completed matching index')
    return corpus, manifest


def validate_index_payloads(store, chunks):
    """Schema metadata alone cannot prove that a partial index contains every chunk."""
    payloads = []
    for start in range(0, len(chunks), 128):
        identifiers = [chunk['chunk_id'] for chunk in chunks[start:start + 128]]
        rows = store.get(identifiers)
        if len(rows) != len(identifiers) or {row['chunk_id'] for row in rows} != set(identifiers):
            raise ValueError('Index is missing chunks or returned unexpected identities')
        payloads.extend(row['payload'] for row in rows)
    if corpus_fingerprint(payloads) != corpus_fingerprint(chunks):
        raise ValueError('Index payloads differ from the immutable corpus')
