"""Load a consistent corpus for Web while keeping historical evaluations pinned."""
import json
from dataclasses import dataclass
from pathlib import Path
import re

from .bm25_search import load_chunks
from .milvus_store import StoreSettings, corpus_fingerprint


@dataclass(frozen=True)
class WebCorpus:
    root: Path
    directory: Path
    collection: str = "sxufe_rag_stage10_v1"
    fingerprint: str | None = None

    @classmethod
    def baseline(cls, root):
        root = Path(root)
        return cls(root, root / "knowledge_base")

    def chunks(self):
        chunks = load_chunks(self.directory / "chunks.jsonl")
        if self.fingerprint and corpus_fingerprint(chunks) != self.fingerprint:
            raise ValueError("Web corpus fingerprint mismatch")
        return chunks

    def catalog(self):
        return json.loads((self.directory / "document_catalog.json").read_text(encoding="utf8"))

    def source_path(self, document):
        directory = self.root / "data/raw"
        group = document.get('raw_group')
        if group in {'additional_notices', 'uploads'}:
            directory /= group
        elif group not in {None, ''}:
            raise ValueError('Invalid source directory')
        directory = directory.resolve()
        path = (directory / document["source_file"]).resolve()
        from .document_formats import SUPPORTED_FORMATS
        if path.parent != directory or path.suffix.lower().lstrip('.') not in SUPPORTED_FORMATS:
            raise ValueError("Invalid local source path")
        return path

    def pdf_path(self, document):
        path = self.source_path(document)
        if path.suffix.lower() != '.pdf':
            raise ValueError('Invalid local PDF path')
        return path


def active_web_corpus(root):
    base = WebCorpus.baseline(root)
    pointer = base.directory / "web_corpus.json"
    if not pointer.is_file():
        return base
    config = json.loads(pointer.read_text(encoding="utf8"))
    return release_corpus(root, config["release"], config["corpus_sha256"])


def release_corpus(root, release, fingerprint):
    if not re.fullmatch(r"v[2-9]|v[1-9]\d+", release):
        raise ValueError("Invalid Web corpus release")
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise ValueError("Invalid Web corpus fingerprint")
    base = WebCorpus.baseline(root)
    collection = StoreSettings(collection_name=f"sxufe_rag_stage10_{release}").collection_name
    return WebCorpus(base.root, base.directory / "releases" / release, collection, fingerprint)
