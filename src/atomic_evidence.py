"""Bind model quotations to immutable source slices; no policy-specific semantics."""
from hashlib import sha256
from .atomic_schema import MAX_REQUIREMENTS

from .citation_generator import find_spans, normalize_with_offsets, source_metadata
from .source_locations import selected_locators, source_location_label


def bind_quote(context, selection):
    source = context.get(selection["evidence_id"])
    if source is None:
        raise ValueError("unknown_evidence")
    quote = selection.get("quote", source["text"]).strip()
    if len(quote) < 4 or len(quote) > 20000:
        raise ValueError("invalid_quote_length")
    spans = find_spans(source["text"], normalize_with_offsets(quote)[0])
    if len(spans) != 1:
        raise ValueError("ambiguous_or_missing_quote")
    start, end = next(iter(spans))
    pages = list(source["pdf_pages"])
    # New parser chunks store chunk-local offsets; older spans use page-local offsets.
    located = [s["pdf_page"] for s in source.get("source_spans", []) if 'pdf_page' in s
               if "chunk_start" in s and s["chunk_start"] < end and s["chunk_end"] > start]
    verified_pages = sorted(set(located)) or pages
    native = {}
    if source.get('source_format', 'pdf') != 'pdf':
        locators = selected_locators(source, start, end)
        if not locators:
            raise ValueError('missing_source_locator')
        native = {'source_format': source['source_format'], 'source_locators': locators,
                  'reference': source_metadata({**source, 'source_locators': locators})['reference'],
                  'location_label': source_location_label({**source, 'source_locators': locators})}
    return {**source_metadata(source), "evidence_id": selection["evidence_id"],
            "chunk_id": source["chunk_id"], "anchor": quote,
            "quote": source["text"][start:end], "quote_start": start, "quote_end": end,
            "anchor_start": start, "anchor_end": end,
            "quote_source": "text", "quote_pdf_page": None,
            "source_text_sha256": sha256(source["text"].encode("utf-8")).hexdigest(),
            "verified_pdf_pages": verified_pages, "validation_status": "valid", **native}


def bind_facts(payload, context):
    requirements = payload["requirements"]
    ids = [r["requirement_id"] for r in requirements]
    if len(ids) != len(set(ids)) or len(ids) > MAX_REQUIREMENTS or any(not x.strip() or len(x)>64 for x in ids):
        raise ValueError("invalid_requirements")
    if any(not r['label'].strip() or len(r['label'])>160 for r in requirements):
        raise ValueError('invalid_requirement_label')
    facts, rejected, seen = [], [], set()
    if len(payload["facts"]) > 48:
        raise ValueError("too_many_facts")
    for fact in payload["facts"]:
        fid = fact["fact_id"]
        if not fid or fid in seen:
            raise ValueError("duplicate_fact_id")
        seen.add(fid)
        try:
            if not fact["text"].strip() or len(fact["text"]) > 600:
                raise ValueError("invalid_fact_length")
            if not fact["requirement_ids"] or not set(fact["requirement_ids"]) <= set(ids):
                raise ValueError("unknown_requirement")
            if not fact["evidence"] or len(fact["evidence"]) > 6:
                raise ValueError("invalid_evidence_count")
            citations = [bind_quote(context, s) for s in fact["evidence"]]
            facts.append({**fact, "citations": citations})
        except ValueError as error:
            rejected.append({"fact_id": fid, "reason": str(error)})
    return facts, rejected


def source_warnings(context):
    warnings = []
    for source in context.values():
        name = source["source_file"]
        if source.get('issue_date'):
            warnings.append(f"{name}：资料落款日期为{source['issue_date']}，不代表当前办理日期。")
        if source.get("effective_status") not in {"current", "effective", "verified_current"}:
            warnings.append(f"{name}：适用年级或现行有效性未完全确认，仅按所附资料说明。")
        attachments = source.get("attachment_status") or {}
        missing = attachments.get("missing") or []
        if missing:
            warnings.append(f"{name}：附件正文未提供（{'、'.join(missing)}），不能确认附件填写细节。")
        warnings.extend(source.get('parsing_warnings') or [])
        if source.get("parsing_method") == "mineru" and source.get('source_format', 'pdf') == 'pdf':
            warnings.append(f"{name}：含自动解析内容，表格及OCR数值以原PDF为准。")
    return list(dict.fromkeys(warnings))
