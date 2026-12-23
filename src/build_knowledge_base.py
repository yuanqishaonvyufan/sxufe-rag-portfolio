"""运行 python -m src.build_knowledge_base，生成页记录、知识片段及审计。"""

import argparse
import json
from pathlib import Path

import pypdf

from .chunking import split_document, table_layout
from .metadata import STRATEGY_VERSION, build_chunk, document_metadata, document_type
from .pdf_parser import parse_pdf


def parse_and_chunk(path: Path, document: dict) -> tuple[list[dict], list[dict]]:
    pages = parse_pdf(path)
    if document["doc_id"] != pages[0]["source_sha256"]:
        raise ValueError(f"SHA-256与资料目录不符，先核实新版本：{path.name}")
    if path.name != document["source"]:
        raise ValueError(f"文件名与资料目录不符：{path.name}")
    sections = split_document(pages, document_type(document))
    chunks = []
    for section in sections:
        chunk = build_chunk(section, document)
        if section.kind == "table":
            chunk.update(table_layout=table_layout(section, pages), table_cell_status="not_reconstructed")
        chunks.append(chunk)
    return pages, chunks


def json_lines(records: list[dict]) -> str:
    return "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)


def update_catalog(document: dict, pages: list[dict], chunks: list[dict]) -> dict:
    return {
        **document, **document_metadata(document), "page_count": len(pages),
        "parsing": {
            "parser": "pypdf", "parser_version": pypdf.__version__, "strategy_version": STRATEGY_VERSION,
            "pages_file": f"data/processed/pages/{document['doc_id']}.jsonl",
            "processed_pdf_pages": [page["pdf_page"] for page in pages],
            "blank_pdf_pages": [page["pdf_page"] for page in pages if page["stats"]["is_blank"]],
            "chunk_count": len(chunks),
        },
    }


def build(root: Path) -> dict:
    from .chunk_audit import audit_documents

    catalog_path = root / "knowledge_base/document_catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if {path.name for path in (root / "data/raw").glob("*.pdf")} != {document["source"] for document in catalog["documents"]}:
        raise ValueError("原始PDF与资料目录清单不一致，先登记并核实资料")
    results = []
    for document in catalog["documents"]:
        pages, chunks = parse_and_chunk(root / "data/raw" / document["source"], document)
        results.append((update_catalog(document, pages, chunks), pages, chunks))
    report, audit = audit_documents(results)
    if audit["errors"]:
        raise ValueError(f"切分审计未通过：{audit['errors']}")
    for document, pages, _ in results:
        write_text(root / document["parsing"]["pages_file"], json_lines(pages))
    write_text(root / "knowledge_base/chunks.jsonl", json_lines([chunk for _, _, chunks in results for chunk in chunks]))
    catalog.update(schema_version=2, documents=[document for document, _, _ in results])
    write_text(catalog_path, json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
    write_text(root / "outputs/chunk_audit.md", report)
    write_text(root / "outputs/audit/task01/chunk_audit.json", json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    return audit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    arguments = parser.parse_args()
    audit = build(arguments.project_root.resolve())
    print(json.dumps(audit["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
