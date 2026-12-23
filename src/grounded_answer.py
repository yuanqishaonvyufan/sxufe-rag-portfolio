"""Render source-grounded answers from exact selectors, with source-derived policy values."""

import re
from hashlib import sha256

from .citation_generator import citation_matches_source, generate_citation, topic_span
from .citation_validator import AnswerFormatError, numeric_skeleton, semantic_key, source_warnings, validate_shape
from .qa_display import build_display_response
from .qa_source_limits import notice_limits
from .question_coverage import normalize_aspects

MAX_SELECTIONS = 40
MAX_PASSAGE_CHARS = 4000


def cited_text(source, citation):
    if citation["quote_source"] == "text":
        return source["text"]
    return next(page["text"] for page in source["table_layout"] if page["pdf_page"] == citation["quote_pdf_page"])


def complete_source_passage(source, citation):
    """Include the selected topical paragraph, keeping antecedents, qualifications and lists."""
    if source.get("chunk_kind") == "table":
        return citation
    text = cited_text(source, citation)
    left, right = topic_span(text, citation["anchor_start"], citation["anchor_end"])
    while left < right and text[left].isspace():
        left += 1
    while right > left and text[right - 1].isspace():
        right -= 1
    if right - left > MAX_PASSAGE_CHARS:
        return {**citation, "validation_status": "source_passage_too_long"}
    return {**citation, "quote": text[left:right], "quote_start": left, "quote_end": right,
            "quote_completeness": "complete_source_topic", "source_text_sha256": sha256(text.encode("utf-8")).hexdigest()}


def table_statement(citation):
    """Render values only from the selected row of a locally verified structured table."""
    row = citation.get("structured_table_row")
    if not row:
        return None
    cells = row["credit_cells"]
    if len(cells) != 1 or cells[0]["unit"] != "学分":
        return None
    cell = cells[0]
    scope = f'{row["parent_category"]} > ' if row["parent_category"] else ""
    statement = (f'{row["row_header"]}为{cell["cell_value"]}学分。' if row["total_row"] else
                 f'{scope}{row["row_header"]}，{cell["column_header"]}为{cell["cell_value"]}学分。')
    selected = next((item for item in citation["structured_evidence"]["rows"] if item["row_id"] == row["record_id"]), None)
    if selected:
        statement += "其中，" + "、".join(f'{item["label"]}{item["credits"]}学分' for item in selected["allocations"]) + "。"
    return statement


def resolve_selection(item, context):
    citation = generate_citation(context, item["evidence_id"], item["anchor_text"], occurrence=1,
                                 evidence_kind=item["evidence_kind"])
    if citation["validation_status"] != "valid":
        return None, citation["validation_status"]
    source = context[item["evidence_id"]]
    if not citation_matches_source(citation, source):
        return None, "source_mismatch"
    if citation["table_context_complete"] is False:
        return None, "table_context_incomplete"
    citation = complete_source_passage(source, citation)
    if citation["validation_status"] != "valid":
        return None, citation["validation_status"]
    if not citation_matches_source(citation, source):
        return None, "source_mismatch"
    table_text = table_statement(citation) if item["evidence_kind"] == "structured_table_row" else None
    if item["evidence_kind"] == "structured_table_row" and table_text is None:
        return None, "table_context_incomplete"
    citation["semantic_status"] = "supported"
    return {"text": table_text or citation["quote"], "citation": citation,
            "support_method": "verified_table_row" if table_text else "original_source_passage"}, None


def same_audience(left, right):
    a, b = left.get("applicable_cohort"), right.get("applicable_cohort")
    return not (a and b and a != "unknown" and b != "unknown" and a != b)


def source_conflicts(citation, context):
    """Flag explicit quantity or negation opposites for the same literal proposition."""
    compared = set()
    negation = re.compile(r"不得|不能|禁止|不允许")
    for sentence in re.split(r"[。；!?！？]", citation["quote"]):
        key = semantic_key(sentence)
        if key:
            compared.add(key)
    conflicts = []
    for eid, other in context.items():
        if eid == citation["evidence_id"] or not same_audience(citation, other):
            continue
        for sentence in re.split(r"[。；!?！？]", other["text"]):
            key = semantic_key(sentence)
            for original in compared:
                opposite_number = "#" in key and key != original and numeric_skeleton(key) == numeric_skeleton(original)
                opposite_negation = (bool(negation.search(key)) != bool(negation.search(original))
                                     and negation.sub("", key) == negation.sub("", original))
                if opposite_number or opposite_negation:
                    conflicts.append(eid)
    return list(dict.fromkeys(conflicts))


def validate_source_answer(payload, context, *, requirements=(), question=""):
    from .qa_schema import SOURCE_OUTPUT_SCHEMA

    validate_shape(payload, SOURCE_OUTPUT_SCHEMA)
    if len(payload["selections"]) > MAX_SELECTIONS:
        raise AnswerFormatError("Too many evidence selections")
    requirements = normalize_aspects(requirements)
    known = {item["aspect_id"] for item in requirements}
    missing = payload["unanswered_aspect_ids"]
    if len(set(missing)) != len(missing) or not set(missing) <= known:
        raise AnswerFormatError("Unknown or duplicate missing aspect")
    claims, decisions, failures, conflicts = [], [], [], []
    seen = set()
    for index, selection in enumerate(payload["selections"], 1):
        result, error = resolve_selection(selection, context)
        fid = f"F{index:02}"
        if error:
            decisions.append({"fact_id": fid, "validation_status": "unsupported", "displayable": False, "reasons": [error]})
            failures.append({"selection": index, "reasons": [error]})
            continue
        cite = result["citation"]
        location = (cite["chunk_id"], cite["quote_source"], cite["quote_pdf_page"], cite["quote_start"], cite["quote_end"])
        if location in seen:
            continue
        seen.add(location)
        conflicting_ids = source_conflicts(cite, context)
        if conflicting_ids:
            conflicts.append({"aspect_id": f"A{index:02}", "aspect": None, "status": "conflict",
                              "evidence_ids": [cite["evidence_id"], *conflicting_ids]})
            decisions.append({"fact_id": fid, "validation_status": "conflict", "displayable": False,
                              "reasons": ["unresolved_source_conflict"]})
            continue
        claims.append({"aspect_id": "sources", "fact_id": fid, "text": result["text"], "citations": [cite],
                       "semantic_status": "supported", "validation_status": "supported",
                       "support_methods": [result["support_method"]]})
        decisions.append({"fact_id": fid, "validation_status": "supported", "displayable": True, "reasons": []})
    coverage = [{"aspect_id": item["aspect_id"], "aspect": item["aspect"], "status": "missing", "evidence_ids": []}
                for item in requirements if item["aspect_id"] in missing]
    coverage.extend(conflicts)
    if failures and not coverage:
        coverage.append({"aspect_id": "failed", "aspect": None, "status": "partial" if claims else "missing", "evidence_ids": []})
    citations = [cite for claim in claims for cite in claim["citations"]]
    result = build_display_response(claims=claims, coverage=coverage, decisions=decisions, failures=failures,
                                    requirements=requirements, warnings=source_warnings(citations, context),
                                    source_limits=notice_limits(question, context))
    # Each item remains an attributed source statement. The model cannot supply prose here.
    result["answer_mode"] = "source_grounded"
    result["selection_audit"] = {"requested": len(payload["selections"]), "displayed_passages": len(claims),
                                 "invalid_selections": len(failures), "requirements_are_auxiliary": True}
    return result
