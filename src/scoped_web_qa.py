"""Web scope and answer validation in a single provider call."""

import json
import re
from hashlib import sha256
from time import perf_counter

from .citation_validator import AnswerFormatError, validate_shape
from .context_builder import build_context, PROMPTS
from .llm_client import GenerationError, MESSAGE_OVERHEAD_RESERVE, prompt_bytes
from .web_answer_options import answer_options, option_key, statement_key
from .qa_display import public_citation
from .narrative_qa import validate_payload, bound_citations
from .narrative_schema import SCOPED_VERSION, SCOPED_SCHEMA
from .qa import parse_answer
from .qa_display import build_display_response
from .question_coverage import plan_atomic_question
from .web_followup_display import show_additional_information, limit_additional_context

SCOPE_MESSAGES = {
    "OUT_OF_SCOPE": "你可以问我山西财经大学的课程、实践、开题、学位、奖助和就业事项。",
    "UNCERTAIN": "请补充课程名称、培养环节或通知标题。",
}
FAILURE_MESSAGES = {
    "provider_http_429": "模型服务繁忙，请稍后再试。",
    "timeout": "回答超时，请稍后再试。",
    "generation_incomplete": "回答没有生成完整，请重新提问。",
    "context_limit": "请把问题拆开提问。",
    "invalid_generated_output": "这次没能生成回答，请稍后再试。",
}


def evidence_for_model(context):
    # Raw layout text duplicates the original chunk. Verified structured rows preserve the table relationships.
    fields = {"evidence_id", "source_file", "policy_version", "applicable_cohort", "issue_date",
              "effective_status", "section", "article_id", "pdf_pages", "text"}
    records = []
    for source in context.values():
        record = {key: value for key, value in source.items() if key in fields and value is not None}
        table = source.get("structured_evidence")
        if table:
            records_for_table, error = bound_citations([source["evidence_id"]], context)
            if not error:
                record["verified_rows"] = [
                    {"row": row["row_header"], "parent": row["parent_category"], "cells": row["credit_cells"]}
                    for cite in records_for_table if (row := cite.get("structured_table_row"))
                ]
        records.append(record)
    return records


def incompatible_research_evidence(question, context):
    # A program curriculum establishes program directions. An institution-level research claim needs a matching source.
    if not re.search(r"(?:学院|学校).*?(?:研究|科研)方向", question) or re.search(r"专业|硕士|博士|培养", question):
        return set()
    return {eid for eid, source in context.items() if "培养方案" in source["source_file"]
            and re.search(r"研究方向|培养方向", source.get("section") or "")}


def model_messages(question, query, history, context, aspects, client, conversation=None):
    system = (PROMPTS / "system_prompt_narrative_v2_3.md").read_text(encoding="utf8")
    intent = conversation["question"] if conversation else question
    incompatible = incompatible_research_evidence(intent, context)
    options = {key: item for key, item in answer_options(context, intent).items()
               if all(c["evidence_id"] not in incompatible for c in item["citations"])}
    # Required bound table cells and practice passages must survive hint trimming.
    labels = {item["aspect"] for item in aspects}
    ordered = sorted(options.items(), key=lambda pair: pair[1].get("required_aspect") not in labels)
    hints = [{"id": key, "text": item["text"], "topic": item["citations"][0].get("section"),
              "evidence_ids": list(dict.fromkeys(c["evidence_id"] for c in item["citations"]))}
             for key, item in ordered]
    evidence = evidence_for_model({eid: source for eid, source in context.items() if eid not in incompatible})
    for eid in incompatible:
        context.pop(eid)
    data = {"question": question, "retrieval_query": query, "conversation_hints": history,
            "required_aspects": aspects, "verified_phrase_options": hints, "evidence": evidence,
            "conversation_action": conversation["action"] if conversation else "new_topic"}

    def messages():
        return [{"role": "system", "content": system},
                {"role": "user", "content": json.dumps(data, ensure_ascii=False, separators=(",", ":"))}]

    budget = client.max_input_tokens - MESSAGE_OVERHEAD_RESERVE
    # Prioritize complete evidence chunks over duplicated phrase hints.
    while hints and prompt_bytes(messages()) > budget:
        options.pop(hints.pop()["id"])
    while evidence and prompt_bytes(messages()) > budget:
        dropped = evidence.pop()["evidence_id"]
        context.pop(dropped)
        hints[:] = [item for item in hints if dropped not in item["evidence_ids"]]
    options = {key: item for key, item in options.items()
               if all(c["evidence_id"] in context for c in item["citations"])}
    return messages(), options


def scoped_result(payload, context, aspects, question, options=None, previous_citations=()):
    validate_shape(payload, SCOPED_SCHEMA)
    scope, declared = payload["scope"], payload["evidence_status"]
    statements = payload["statements"]
    if scope in SCOPE_MESSAGES:
        # The classification is usable even when the model populated redundant
        # fields. This branch has a fixed message and exposes no model content.
        return {**build_display_response(), "answer": SCOPE_MESSAGES[scope],
                "answer_mode": "narrative", "scope_status": scope, "evidence_status": None,
                "generation_state": "completed", "reference_citations": []}
    if payload["cite_previous_answer"]:
        if not previous_citations:
            return {**build_display_response(), "answer": "这段会话的上一条回答没有可核查的引用。请指明要查找的规定。",
                    "answer_mode": "narrative", "scope_status": scope, "evidence_status": "INSUFFICIENT_EVIDENCE"}
        references = [public_citation(c) for c in previous_citations]
        names = {}
        for cite in references:
            names.setdefault(cite["source_file"], {})[cite["evidence_id"]] = None
        return {**build_display_response(), "answer": "上一条回答引用了以下文件：\n\n" +
                "\n".join(f"- 《{name}》 " + " ".join(f"[{eid}]" for eid in ids) for name, ids in names.items()),
                "answer_mode": "narrative", "scope_status": scope, "evidence_status": "ANSWERED",
                "status": "answered", "reference_citations": references, "citations": references}
    if declared == "INSUFFICIENT_EVIDENCE":
        statements = []
    selected = list(dict.fromkeys(payload["selected_option_ids"])) if declared != "INSUFFICIENT_EVIDENCE" else []
    if len(statements) > 30:
        raise AnswerFormatError("Too many free-text claims")
    options = options or {}
    # IDs are only selectors into this bounded, request-local options map.
    # Trim redundant selections separately from controlling untrusted prose.
    selected = selected[:30]
    # Exact program-produced claims can also arrive verbatim in the prose field.
    by_text = {(option_key(item["text"]), frozenset(c["evidence_id"] for c in item["citations"])): key
               for key, item in options.items()}
    prose = []
    for statement in statements:
        matched = by_text.get((statement_key(statement["text"]), frozenset(statement["evidence_ids"])))
        if matched is None or len(set(statement["evidence_ids"])) != len(statement["evidence_ids"]):
            prose.append(statement)
        elif matched not in selected:
            selected.append(matched)
    # Complete explicitly requested practice subtopics only when a single retained
    # passage establishes the full condition in the same cited source.
    if any(key in options for key in selected):
        labels = {item["aspect"] for item in aspects}
        matches = {}
        for key, item in options.items():
            if item.get("required_aspect") in labels:
                matches.setdefault(item["required_aspect"], []).append(key)
        for label, keys in matches.items():
            if label == "课程及实践类别学分分配":
                selected_tables = {options[key]["citations"][0]["evidence_id"] for key in selected if key in keys}
                if len(selected_tables) == 1:
                    table_id = selected_tables.pop()
                    selected.extend(key for key in keys if key not in selected
                                    and options[key]["citations"][0]["evidence_id"] == table_id)
            elif len(keys) == 1 and keys[0] not in selected:
                selected.append(keys[0])
    approved = []
    seen = set()
    selected_items = [(option_key(item["text"]), tuple(c["evidence_id"] for c in item["citations"]))
                      for key in selected if (item := options.get(key))]
    for key in selected:
        if key in options:
            item = options[key]
            identity = (option_key(item["text"]), tuple(c["evidence_id"] for c in item["citations"]))
            if identity in seen:
                continue
            if any(identity[0] != other_key and len(identity[0]) >= 12 and identity[0] in other_key
                   and identity[1] == other_ids for other_key, other_ids in selected_items):
                continue
            seen.add(identity)
            approved.append({"fact_id": key, "aspect_id": "answer", "text": item["text"],
                             "citations": item["citations"], "semantic_status": "supported",
                             "validation_status": "supported", "support_methods": ["verified_source_option"]})
    known = {a["aspect_id"] for a in aspects}
    missing = list(dict.fromkeys(aid for aid in payload["unanswered_aspect_ids"] if aid in known))
    invalid = [{"option_id": key, "reasons": ["unknown_option"]} for key in selected if key not in options]
    result = validate_payload({"statements": prose, "unanswered_aspect_ids": missing},
                              context, aspects, question, approved=approved, rejections=invalid,
                              infer_notice_limits=bool(approved or prose))
    state = result["status"]
    evidence_status = {"answered": "ANSWERED", "partial": "PARTIAL", "conflict": "VALIDATION_BLOCKED",
                       "insufficient": "INSUFFICIENT_EVIDENCE"}[state]
    if state == "insufficient" and result["validation_summary"]["rejected"]:
        evidence_status = "VALIDATION_BLOCKED"
    if state == "answered" and declared == "PARTIAL":
        result["status"] = "partial"
        result["decision_status"] = result["semantic_status"] = "partial"
        evidence_status = "PARTIAL"
        if not result["missing_information"]:
            result["missing_information"] = ["现有资料只能确认已列出的内容，其余细节请向学院核实。"]
    return {**result, "scope_status": scope, "evidence_status": evidence_status}


class ScopedWebQA:
    def __init__(self, client, trace=None):
        self.client, self.trace = client, trace

    def answer(self, question, query, history, hits, *, started=None, previous_citations=(), conversation=None):
        start = started if started is not None else perf_counter()
        context = build_context(hits["context"], top_k=10)
        if conversation and conversation["action"] == "more":
            context = limit_additional_context(context, history)
        intent = conversation["question"] if conversation else question
        aspects = plan_atomic_question(intent)["aspects"]
        messages, options = model_messages(question, query, history, context, aspects, self.client, conversation)
        response, rejected = None, []
        try:
            response = self.client.generate(messages)
            result = scoped_result(parse_answer(response.content), context, aspects, intent, options, previous_citations)
            rejected = result.pop("rejected_statements", [])
            if conversation and conversation["action"] == "more" and result["scope_status"] == "IN_SCOPE":
                result = show_additional_information(result, conversation.get("previously_answered", history))
        except (GenerationError, AnswerFormatError, ValueError, KeyError) as error:
            kind = error.kind if isinstance(error, GenerationError) else "invalid_generated_output"
            response = getattr(error, "generation", None) or response
            result = {**build_display_response(failure={"kind": kind}), "answer_mode": "narrative",
                      "scope_status": None, "evidence_status": "GENERATION_FAILED", "generation_state": "failed",
                      "failure_message": FAILURE_MESSAGES.get(kind, "模型暂时无法完成回答，请稍后再试。")}
        result.update(model=self.client.model, provider=self.client.provider, schema_version=SCOPED_VERSION,
                      prompt_version="system-narrative-v2.3.0",
                      usage={"input_tokens": response.input_tokens if response else None,
                             "output_tokens": response.output_tokens if response else None,
                             "prompt_utf8_bytes": prompt_bytes(messages)},
                      latency_ms={**hits.get("timing_ms", {}), "generation": (
                          response.elapsed_ms if response else None),
                          "end_to_end": (perf_counter() - start) * 1000})
        if self.trace:
            result["trace_id"] = self.trace({
                "messages_sha256": sha256(json.dumps(messages, ensure_ascii=False).encode()).hexdigest(),
                "retrieval": {name: [hit["chunk"]["chunk_id"] for hit in hits.get(name) or []]
                              for name in ("bm25", "vector", "fused", "reranked", "context")},
                "sent_evidence": {eid: item["chunk_id"] for eid, item in context.items()},
                "options_sent": {key: item["text"] for key, item in options.items()},
                "raw_response": response.content if response else None,
                "result": result, "rejected_statements": rejected,
            })
        return result
