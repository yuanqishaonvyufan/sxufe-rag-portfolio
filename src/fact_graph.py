"""Validate versioned fact references, then derive evidence from fact nodes."""

import re

from .qa_schema import COMPACT_SCHEMA_VERSION, EXACT_ANCHOR_SCHEMAS, V3_SCHEMA_VERSION, schema_for
from .qa_source_limits import notice_limits
from .question_coverage import check_category_coverage, check_explicit_requirements
from .citation_validator import (AnswerFormatError, aspect_key, index_aspects, reconcile_requirements,
                                 render_decision, resolve_aspect, validate_shape, error_status)


def project_graph(payload, context, version=V3_SCHEMA_VERSION):
    validate_shape(payload, schema_for(version))
    facts = {}
    for fact in payload["facts"]:
        fid = fact["fact_id"]
        if not re.fullmatch(r"F[0-9]{2,}", fid) or fid in facts:
            raise AnswerFormatError("Duplicate or invalid fact ID")
        if version == COMPACT_SCHEMA_VERSION:
            fact = {**fact, "evidence": [{**ref, "fact_id": fid, "anchor_occurrence": 1} for ref in fact["evidence"]]}
        facts[fid] = fact
    coverage, grouped, referenced = [], {}, set()
    for item in payload["coverage_items"]:
        ids = item["fact_ids"]
        if len(set(ids)) != len(ids) or any(fid not in facts for fid in ids):
            raise AnswerFormatError("Duplicate or unknown coverage fact ID")
        if (item["status"] == "missing") != (not ids):
            raise AnswerFormatError("Coverage state and fact references disagree")
        referenced.update(ids)
        evidence = list(dict.fromkeys(ref["evidence_id"] for fid in ids for ref in facts[fid]["evidence"]))
        coverage.append({key: value for key, value in item.items() if key != "fact_ids"} | {"evidence_ids": evidence})
        grouped[item["aspect_id"]] = [{**facts[fid], "aspect_id": item["aspect_id"]} for fid in ids]
    if referenced != set(facts):
        raise AnswerFormatError("Orphan fact node")
    aspects = index_aspects({"coverage_items": coverage}, context)
    if version != COMPACT_SCHEMA_VERSION:
        missing = {aspect_key(text) for text in payload["missing_information"]}
        if missing != {aspect_key(item["aspect"]) for item in coverage if item["status"] == "missing"}:
            raise AnswerFormatError("Missing information and coverage disagree")
    return aspects, grouped


def validate_fact_graph(payload, context, *, required_aspects=(), version=V3_SCHEMA_VERSION, question=""):
    aspects, grouped = project_graph(payload, context, version)
    declared = {item["aspect_id"]: item for item in payload["coverage_items"]}
    claims, coverage, decisions, failures = [], [], [], []
    for aid, item in aspects.items():
        valid, resolved, fact_decisions, errors = resolve_aspect(item, grouped[aid], context)
        coverage.append(resolved)
        claims.extend(valid)
        decisions.extend(fact_decisions)
        if errors:
            failures.append({"aspect_id": aid, "reasons": list(dict.fromkeys(errors)), "semantic_status": error_status(errors)})
    # Shared facts can satisfy multiple aspects; any scoped conflict withholds that node globally.
    blocked = {item["fact_id"] for item in decisions if not item["displayable"]}
    unique = {item["fact_id"]: item for item in claims if item["fact_id"] not in blocked}
    claims = list(unique.values())
    for item in coverage:
        fids = declared[item["aspect_id"]]["fact_ids"]
        if any(fid in blocked for fid in fids) and item["status"] == "supported":
            item["status"] = "partial" if any(fid in unique for fid in fids) else "missing"
        if item["status"] != "conflict":
            item["evidence_ids"] = list(dict.fromkeys(cite["evidence_id"] for fid in fids if fid in unique
                                                      for cite in unique[fid]["citations"]))
        item["fact_ids"] = list(fids)
    for item in decisions:
        if item["fact_id"] in blocked and item["displayable"]:
            item.update(displayable=False, validation_status="conflict", reasons=["shared_fact_in_restricted_dimension"])
    reconcile_requirements(coverage, claims, decisions, required_aspects)
    completeness = check_explicit_requirements(coverage, claims)
    if version == COMPACT_SCHEMA_VERSION:
        completeness.extend(check_category_coverage(coverage, claims, context))
    if version in EXACT_ANCHOR_SCHEMAS:
        emitted = {aspect_key(item["aspect"]) for item in payload["coverage_items"]}
        completeness.extend({"aspect_id": item["aspect_id"], "reason": "required_dimension_omitted"}
                            for item in coverage if item["aspect_id"].startswith("Q") and aspect_key(item["aspect"]) not in emitted)
    limits = notice_limits(question, context) if version in EXACT_ANCHOR_SCHEMAS else ()
    result = render_decision(context, coverage, claims, decisions, failures, required_aspects, source_limits=limits)
    result["protocol_audit"] = {"schema_version": version, "fact_count": len(payload["facts"]),
                                 "evidence_origin": "derived_from_fact_nodes", "orphan_facts": [],
                                 "declared_coverage": [{key: item[key] for key in ("aspect_id", "status", "fact_ids")}
                                                       for item in payload["coverage_items"]],
                                 "completeness_diagnostics": completeness,
                                 "derived_evidence_ids": {aid: [eid for eid in item["evidence_ids"] if eid in context]
                                                          for aid, item in aspects.items()}}
    return result
