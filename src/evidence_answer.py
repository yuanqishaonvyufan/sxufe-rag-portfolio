"""Bind model-selected evidence IDs to original text and verified table records."""

import re
from hashlib import sha256

from .citation_generator import citation_matches_source, source_metadata
from .citation_validator import AnswerFormatError, source_warnings, validate_shape
from .grounded_answer import MAX_PASSAGE_CHARS, source_conflicts, resolve_selection
from .qa_display import build_display_response
from .qa_source_limits import notice_limits
from .question_coverage import normalize_aspects
from .structured_evidence import load_verified_table

MAX_EVIDENCE_IDS = 20


def text_passage(evidence_id, source):
    text = source["text"]
    if not text.strip() or len(text) > MAX_PASSAGE_CHARS:
        return [], "invalid_source_length"
    articles = set(re.findall(r"(?m)^\s*(第[一二三四五六七八九十百零〇\d]+条)", text))
    if articles and articles != {source.get("article_id")}:
        return [], "mixed_article_source"
    citation = {
        **source_metadata(source), "evidence_id": evidence_id, "chunk_id": source["chunk_id"],
        "anchor": text, "anchor_occurrence": 1, "anchor_origin": "program",
        "selector_kind": "evidence_id", "source_text_sha256": sha256(text.encode("utf8")).hexdigest(),
        "quote": text, "quote_source": "text", "quote_pdf_page": None, "quote_start": 0, "quote_end": len(text),
        "anchor_start": 0, "anchor_end": len(text), "validation_status": "valid",
        "semantic_status": "supported", "evidence_kind": "text", "verified_pdf_pages": None,
        "structured_table_row": None,
    }
    if not citation_matches_source(citation, source):
        return [], "source_mismatch"
    return [{"text": text, "citation": citation, "support_method": "original_source_chunk"}], None


def table_passages(evidence_id, source, context):
    table = load_verified_table(source)
    if table is None:
        return [], "unverified_table"
    # Expand only verified relations. Course lines in raw layout have no inferred cell mapping.
    records = [*table.get("category_records", []), *table["rows"]]
    if table.get("total_record"):
        records.append(table["total_record"])
    records.extend(table.get("annotations", []))
    results, seen = [], set()
    for record in records:
        kind = "text" if record.get("record_type") == "text_annotation" else "structured_table_row"
        item = {"evidence_id": evidence_id, "anchor_text": record["source_quote"], "evidence_kind": kind}
        resolved, error = resolve_selection(item, context)
        if error:
            return [], "table_record_mismatch"
        cite = resolved["citation"]
        identity = (cite["quote_source"], cite["quote_start"], cite["quote_end"])
        if identity in seen:
            continue
        seen.add(identity)
        cite["anchor_origin"] = "program"
        results.append(resolved)
    return (results, None) if results else ([], "unverified_table")


def bind_evidence_id(evidence_id, context):
    if not re.fullmatch(r"E[0-9]{2,}", evidence_id) or evidence_id not in context:
        return [], "unknown_evidence"
    source = context[evidence_id]
    if (source.get("evidence_id") != evidence_id
            or sum(item["chunk_id"] == source["chunk_id"] for item in context.values()) != 1):
        return [], "ambiguous_evidence_identity"
    if source.get("chunk_kind") == "table":
        return table_passages(evidence_id, source, context)
    return text_passage(evidence_id, source)


def validate_evidence_answer(payload, context, *, requirements=(), question=""):
    from .qa_schema import EVIDENCE_OUTPUT_SCHEMA

    validate_shape(payload, EVIDENCE_OUTPUT_SCHEMA)
    selected = payload["evidence_ids"]
    if len(selected) > MAX_EVIDENCE_IDS or len(set(selected)) != len(selected):
        raise AnswerFormatError("Duplicate or excessive evidence IDs")
    requirements = normalize_aspects(requirements)
    known = {item["aspect_id"] for item in requirements}
    missing = payload["unanswered_aspect_ids"]
    if len(set(missing)) != len(missing) or not set(missing) <= known:
        raise AnswerFormatError("Unknown or duplicate missing aspect")
    claims, failures, decisions, conflicts, bindings = [], [], [], [], []
    for number, evidence_id in enumerate(selected, 1):
        passages, error = bind_evidence_id(evidence_id, context)
        bindings.append({"selection": number, "evidence_id": evidence_id if evidence_id in context else None,
                         "status": "bound" if not error else "rejected", "reason": error})
        if error:
            failures.append({"selection": number, "reasons": [error]})
            continue
        for passage in passages:
            cite = passage["citation"]
            conflicting = source_conflicts(cite, context)
            fid = f"F{len(decisions) + 1:02}"
            if conflicting:
                conflicts.append({"aspect_id": fid, "status": "conflict",
                                  "evidence_ids": [cite["evidence_id"], *conflicting]})
                decisions.append({"fact_id": fid, "validation_status": "conflict", "displayable": False,
                                  "reasons": ["unresolved_source_conflict"]})
                continue
            claims.append({"aspect_id": "sources", "fact_id": fid, "text": passage["text"],
                           "citations": [cite], "validation_status": "supported", "semantic_status": "supported",
                           "support_methods": [passage["support_method"]]})
            decisions.append({"fact_id": fid, "validation_status": "supported", "displayable": True, "reasons": []})
    coverage = [{"aspect_id": item["aspect_id"], "status": "missing", "evidence_ids": []}
                for item in requirements if item["aspect_id"] in missing]
    coverage.extend(conflicts)
    citations = [cite for claim in claims for cite in claim["citations"]]
    limits = notice_limits(question, context)
    if failures:
        limits = [*limits, "部分所选证据未通过来源核验，该部分未展示。"]
    result = build_display_response(claims=claims, coverage=coverage, decisions=decisions, failures=failures,
                                    requirements=requirements, warnings=source_warnings(citations, context),
                                    source_limits=limits)
    result["answer_mode"] = "evidence_id"
    result["evidence_binding_audit"] = {"selected": len(selected), "bound": sum(x["status"] == "bound" for x in bindings),
                                       "rejected": len(failures), "bindings": bindings}
    return result
