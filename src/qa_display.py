"""Project validated QA decisions onto the only user-facing response format."""

MISSING = "现有资料暂时无法确认该项信息。"
REFUSAL = "现有资料不足，无法确认相关结论。"
CONFLICT = "现有资料存在冲突，无法确定统一要求。"
ERROR = "本次未能给出可核查的回答。"


def public_citation(citation):
    fields = ("evidence_id", "chunk_id", "document_id", "anchor", "quote", "source_file", "pdf_pages", "verified_pdf_pages",
              'source_format', 'source_locators', 'location_label',
              "section", "section_id", "chapter", "article_id", "policy_version", "applicable_cohort",
              "effective_status", "issue_date", "reference", "validation_status", "semantic_status",
              "quote_source", "quote_pdf_page", "quote_start", "quote_end", "source_text_sha256",
              "selector_kind", "anchor_origin", "anchor_occurrence", "anchor_start", "anchor_end", "structured_table_row")
    return {key: citation[key] for key in fields if key in citation}


def build_display_response(*, claims=(), coverage=(), decisions=(), failures=(), requirements=(),
                           warnings=(), source_limits=(), failure=None, empty_question=False):
    """Accept only verified claims, program decisions, and caller/planner labels."""
    labels = {item["aspect_id"]: item["aspect"] for item in requirements}
    public_coverage = []
    for item in coverage:
        projected = {key: item[key] for key in ("aspect_id", "status", "evidence_ids", "fact_ids") if key in item}
        projected["aspect"] = labels.get(item["aspect_id"])
        public_coverage.append(projected)
    claims = [{**{key: fact[key] for key in ("aspect_id", "fact_id", "text", "semantic_status",
                "validation_status", "support_methods") if key in fact},
               "citations": [public_citation(cite) for cite in fact["citations"]]} for fact in claims
              if not failure and fact["validation_status"] == fact["semantic_status"] == "supported"
              and fact["citations"] and all(cite["validation_status"] == "valid" and cite["semantic_status"] == "supported"
                                           for cite in fact["citations"])]
    missing = list(dict.fromkeys(item["aspect"] or MISSING for item in public_coverage
                                if item["status"] in {"missing", "partial"}))
    conflicts = [item for item in public_coverage if item["status"] == "conflict"]
    status = None if failure else "conflict" if conflicts else "insufficient" if not claims else "partial" if missing or source_limits else "answered"
    decision_status = {None: None, "answered": "supported", "partial": "partial", "conflict": "conflict",
                       "insufficient": "needs_more_evidence"}[status]
    if not failure and decisions and all(item["validation_status"] == "unsupported" for item in decisions):
        decision_status = "unsupported"
    lines = [fact["text"] + " " + " ".join(f"[{eid}]" for eid in dict.fromkeys(
        cite["evidence_id"] for cite in fact["citations"])) for fact in claims]
    if failure:
        lines.append(ERROR)
    elif conflicts:
        lines.append(CONFLICT)
    elif not claims:
        lines.append("请提供办事问题。" if empty_question else REFUSAL)
    if missing:
        named = [label for label in missing if label != MISSING]
        if named:
            lines.append("无法确认的部分：" + "；".join(named) + "。")
        if MISSING in missing:
            lines.append(MISSING)
    lines.extend(source_limits)
    lines.extend(warnings)
    answer = "\n".join(lines)
    return {"answer": answer, "draft_answer": answer, "status": status, "displayable": failure is None,
            "decision_status": decision_status, "semantic_status": decision_status, "claims": claims,
            "citations": [cite for fact in claims for cite in fact["citations"]], "coverage_items": public_coverage,
            "missing_information": missing + list(source_limits), "warnings": list(warnings), "conflicts": conflicts,
            "citation_failures": list(failures), "fact_decisions": [{key: val for key, val in item.items() if key != "text"}
                                                                   for item in decisions], "failure": failure}
