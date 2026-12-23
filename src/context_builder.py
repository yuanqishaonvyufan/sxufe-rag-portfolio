"""Build deterministic citation references and versioned model messages."""

import json
from pathlib import Path, PureWindowsPath
from string import Template
from .structured_evidence import load_verified_table, context_table

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
LEGACY_PROMPT_VERSION = "system-v1.0.0/context-v1.0.0"
PREVIOUS_PROMPT_VERSION = "system-v2.0.0/context-v2.0.0"
V2_PROMPT_VERSION = "system-v2.1.0/context-v2.1.0"
V3_PROMPT_VERSION = "system-v3.0.0/context-v3.0.0"
PROMPT_VERSION = "system-v4.0.0/context-v4.0.0"
COMPACT_PROMPT_VERSION = "system-v4.1.0/context-v4.1.0"
SOURCE_PROMPT_VERSION = "system-final-v1.0.0/context-final-v1.0.0"
EVIDENCE_PROMPT_VERSION = "system-evidence-v1.0.0/context-evidence-v1.0.0"
DEFAULT_TOP_K = 10
EVIDENCE_FIELDS = (
    "policy_version", "version_status", "effective_status", "effective_status_note", "applicable_cohort",
    "issue_date", "chapter", "section", "section_id", "article_id", "chunk_kind", "attachment_status",
    "notice_context", "date_events", "table_cell_status",
)


def evidence_record(chunk, evidence_id):
    source, pages = chunk["source_file"], chunk["pdf_pages"]
    if not source or source != PureWindowsPath(source).name or any(
        type(page) is not int or page < 1 for page in pages
    ):
        raise ValueError("Invalid evidence source metadata")
    if chunk.get('source_format', 'pdf') == 'pdf' and not pages:
        raise ValueError('Missing PDF physical pages')
    if chunk.get('source_format', 'pdf') != 'pdf':
        from .source_locations import validate_locator
        if pages or not chunk.get('source_locators'):
            raise ValueError('Missing native source locators')
        for locator in chunk['source_locators']:
            validate_locator(locator)
    if not chunk["text"].strip() or not (chunk.get("section_id") or chunk.get("article_id")):
        raise ValueError("Missing evidence text or section")
    record = {"evidence_id": evidence_id, "chunk_id": chunk["chunk_id"],
              "source_file": source, "pdf_pages": list(pages), "text": chunk["text"]}
    record.update({field: chunk.get(field) for field in EVIDENCE_FIELDS})
    if chunk.get('source_format', 'pdf') != 'pdf':
        for field in ('source_format', 'source_locators', 'source_spans', 'parsing_method', 'parser_version', 'parsing_warnings'):
            record[field] = chunk.get(field)
    if chunk.get("table_layout"):
        record["table_layout"] = [{key: page[key] for key in ("pdf_page", "text")} for page in chunk["table_layout"]]
    if chunk.get("parsing_method") == "mineru":
        for field in ("source_spans", "parsing_method", "parser_version"):
            record[field] = chunk[field]
        if chunk.get('section_path'):record['section_path']=chunk['section_path']
    if chunk.get("chunk_kind") == "table" and chunk.get("parsing_method") != "mineru" and chunk.get('source_format', 'pdf') == 'pdf':
        table = load_verified_table(chunk)
        if table is not None:
            record["structured_evidence"] = context_table(table)
    return record


def build_context(ranked_hits, *, top_k=DEFAULT_TOP_K):
    if type(top_k) is not int or top_k < 1:
        raise ValueError("top_k must be a positive integer")
    context, seen = {}, set()
    for hit in ranked_hits:
        chunk = hit["chunk"]
        if chunk["chunk_id"] in seen:
            continue
        evidence_id = f"E{len(context) + 1:02}"
        context[evidence_id] = evidence_record(chunk, evidence_id)
        seen.add(chunk["chunk_id"])
        if len(context) == top_k:
            break
    return context


def build_messages(question, context, *, version=PROMPT_VERSION, required_aspects=(), topic_hints=()):
    data = {"question": question, "evidence": list(context.values())}
    system, template = "system_prompt.md", "context_template.md"
    if version == EVIDENCE_PROMPT_VERSION:
        data["required_aspects"] = list(required_aspects)
        system, template = "system_prompt_evidence.md", "context_template_evidence.md"
    elif version == SOURCE_PROMPT_VERSION:
        data["required_aspects"] = list(required_aspects)
        system, template = "system_prompt_final.md", "context_template_final.md"
    elif version == COMPACT_PROMPT_VERSION:
        data["required_aspects"] = list(required_aspects)
        system, template = "system_prompt_v4_1.md", "context_template_v4_1.md"
    elif version == PROMPT_VERSION:
        data["required_aspects"] = list(required_aspects)
        data["topic_hints"] = list(topic_hints)
        system, template = "system_prompt_v4.md", "context_template_v4.md"
    elif version == V3_PROMPT_VERSION:
        data["required_aspects"] = list(required_aspects)
        system, template = "system_prompt_v3.md", "context_template_v3.md"
    elif version == V2_PROMPT_VERSION:
        data["required_aspects"] = list(required_aspects)
        system, template = "system_prompt_v2_1.md", "context_template_v2_1.md"
    elif version == PREVIOUS_PROMPT_VERSION:
        data["required_aspects"] = list(required_aspects)
        system, template = "system_prompt_v2.md", "context_template_v2.md"
    elif version != LEGACY_PROMPT_VERSION:
        raise ValueError("Unknown prompt version")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    template = Template((PROMPTS / template).read_text(encoding="utf-8"))
    return [
        {"role": "system", "content": (PROMPTS / system).read_text(encoding="utf-8")},
        {"role": "user", "content": template.substitute(payload=payload)},
    ]
