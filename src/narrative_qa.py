"""Generate prose once, then validate it against program-bound original citations.

Reuses the Task05 citation, numeric, qualifier and semantic checks. A rejection
is explicit; source excerpts never replace the generated answer silently.
"""

import json
import re
from hashlib import sha256
from pathlib import Path
from string import Template
from time import perf_counter

from .citation_validator import (AnswerFormatError, body_numeric_facts, numeric_facts,
    reversed_qualifier, has_unverified_reference, semantic_key, validate_shape, source_warnings)
from .context_builder import build_context
from .evidence_answer import bind_evidence_id
from .fact_support import automatic_support, source_quote
from .scoped_fact_support import scoped_support
from .grounded_answer import source_conflicts
from .llm_client import GenerationError, prompt_bytes
from .narrative_schema import VERSION, SCHEMA
from .qa import parse_answer
from .qa_display import build_display_response, public_citation
from .qa_source_limits import notice_limits
from .question_coverage import plan_atomic_question

PROMPT_VERSION = "system-narrative-v1.1.0/context-narrative-v1.1.0"
PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


def model_messages(question, context, aspects):
    from .narrative_options import verified_options
    payload = json.dumps({"question": question, "required_aspects": aspects,
                          "verified_phrase_options": verified_options(context, question),
                          "evidence": list(context.values())}, ensure_ascii=False, separators=(",", ":"))
    return [{"role": "system", "content": (PROMPTS / "system_prompt_narrative_v1_1.md").read_text(encoding="utf8")},
            {"role": "user", "content": Template((PROMPTS / "context_template_narrative_v1_1.md").read_text(encoding="utf8")).substitute(payload=payload)}]


def bound_citations(ids, context):
    citations = []
    if not ids or len(set(ids)) != len(ids):
        return [], ["missing_or_duplicate_evidence"]
    for eid in ids:
        passages, error = bind_evidence_id(eid, context)
        if error:
            return [], [error]
        citations.extend(p["citation"] for p in passages)
    return citations, []


def validate_statement(text, citations, context):
    if not text.strip() or len(text) > 1200:
        return [], ["empty_or_excessive_statement"]
    if has_unverified_reference(text, {c["article_id"] for c in citations}):
        return [], ["unverified_reference"]
    if body_numeric_facts(text, citations) - set().union(*(numeric_facts(c["quote"]) for c in citations)):
        return [], ["numeric_support_mismatch"]
    if reversed_qualifier(text, citations):
        return [], ["qualifier_support_mismatch"]
    if any(source_conflicts(c, context) for c in citations):
        return [], ["unresolved_source_conflict"]
    from .narrative_proof import attributed_body, list_member_supported, complete_literal_clause
    body = attributed_body(text, citations)
    if list_member_supported(body, citations, semantic_key) or complete_literal_clause(body, citations):
        return citations, []
    proof = automatic_support(body, citations, semantic_key, calibrated=True)
    if proof["status"] == "supported":
        used = [c for c in citations if c["evidence_id"] in proof["used_evidence_ids"]]
        return used, []
    indexes, _ = scoped_support(body, citations, context, semantic_key, source_quote)
    return ([citations[i] for i in indexes], []) if indexes else ([], ["semantic_support_unproven"])


def validate_payload(payload, context, aspects, question, *, approved=(), rejections=(), infer_notice_limits=True):
    validate_shape(payload, SCHEMA)
    if len(payload["statements"]) > 30:
        raise AnswerFormatError("Too many generated statements")
    known = {a["aspect_id"] for a in aspects}
    missing = payload["unanswered_aspect_ids"]
    if len(set(missing)) != len(missing) or not set(missing) <= known:
        raise AnswerFormatError("Unknown missing aspect")
    claims, rejected, reference_map = list(approved), list(rejections), {}
    for i, item in enumerate(payload["statements"], 1):
        citations, errors = bound_citations(item["evidence_ids"], context)
        for c in citations:
            reference_map[(c["evidence_id"], c["quote_source"], c["quote_start"], c["quote_end"])] = c
        if not errors:
            citations, errors = validate_statement(item["text"], citations, context)
        if errors:
            rejected.append({"statement": i, "text": item["text"], "reasons": errors})
            continue
        # Prefer the smallest independently sufficient citation; keep joint evidence when needed.
        for single in citations:
            supported, single_errors = validate_statement(item["text"], [single], context)
            if not single_errors:
                citations = supported
                break
        if approved and any(semantic_key(fact["text"]) == semantic_key(item["text"])
                            and {c["evidence_id"] for c in fact["citations"]} == set(item["evidence_ids"])
                            for fact in claims):
            continue
        claims.append({"fact_id": f"N{i:02}", "aspect_id": "answer", "text": item["text"].strip(),
                       "citations": citations, "semantic_status": "supported", "validation_status": "supported",
                       "support_methods": ["task05_bound_citation_and_fact_validation"]})
    coverage = [{"aspect_id": aid, "status": "missing", "evidence_ids": []} for aid in missing]
    limit_sources = context if infer_notice_limits else {}
    limits = notice_limits(question + (" 材料 时间" if re.search("申请|补贴", question) else ""), limit_sources)
    result = build_display_response(claims=claims, coverage=coverage, requirements=aspects,
                                    warnings=source_warnings([c for f in claims for c in f["citations"]], context),
                                    source_limits=limits)
    if rejected:
        result["status"] = "partial" if claims else "insufficient"
        result["decision_status"] = result["semantic_status"] = "partial" if claims else "needs_more_evidence"
        result["warnings"].insert(0, f"模型生成的{len(rejected)}条内容未通过事实核验，已剔除；参考依据与模型回答分开展示。")
    lines = [f["text"] + " " + " ".join(f"[{eid}]" for eid in dict.fromkeys(c["evidence_id"] for c in f["citations"])) for f in claims]
    result["answer"] = "\n\n".join(lines) if len(lines) < 3 else "\n".join("- " + s for s in lines)
    if not claims:
        result["answer"] = ("模型已完成生成，但没有内容通过本次事实核验，无法提供可靠结论。"
                            if rejected else "现有资料不足以确认这个问题，暂时无法给出有依据的答案。")
    result.update(answer_mode="narrative", generation_state="partial" if rejected and claims else "rejected" if rejected else "completed",
                  reference_citations=[public_citation(c) for c in ({(c['evidence_id'], c['quote_source'], c['quote_start'], c['quote_end']): c for claim in claims for c in claim['citations']}.values() if claims else reference_map.values())],
                  validation_summary={"generated": len(payload["statements"]) + len(approved) + len(rejections), "accepted": len(claims), "rejected": len(rejected)},
                  rejected_statements=rejected)
    return result


class NarrativeQAService:
    def __init__(self, client, *, trace=None):
        self.client, self.trace = client, trace

    def answer_with(self, question, retriever):
        started = perf_counter()
        hits = retriever.search(question, top_k=10)
        context = build_context(hits["context"], top_k=10)
        aspects = plan_atomic_question(question)["aspects"]
        messages = model_messages(question, context, aspects)
        response, rejected, failure = None, [], None
        try:
            if not context:
                raise GenerationError("no_evidence")
            response = self.client.generate(messages)
            result = validate_payload(parse_answer(response.content), context, aspects, question)
            rejected = result.pop("rejected_statements")
        except (GenerationError, AnswerFormatError, ValueError, KeyError) as error:
            kind = error.kind if isinstance(error, GenerationError) else "invalid_generated_output"
            response = getattr(error, "generation", None) or response
            failure = {"kind": kind}
            result = build_display_response(failure=failure)
            messages_by_kind = {
                "context_limit": "检索上下文超出本地生成预算，本次未向生成模型发送请求。请缩小问题范围；系统不会自动截断证据。",
                "no_evidence": "现有资料没有找到可用证据，本次未调用生成模型。请确认问题属于当前资料范围。",
                "timeout": "生成模型响应超时，本次结果未展示，也不会自动重试。",
                "generation_incomplete": "模型返回的回答不完整，未展示未通过核验的内容。",
            }
            result.update(answer_mode="narrative", generation_state="failed", reference_citations=[],
                          failure_message=messages_by_kind.get(kind, "模型生成失败，未展示未通过核验的内容；本次不会自动重试。"))
        result.update(model=self.client.model, provider=self.client.provider, schema_version=VERSION,
                      prompt_version=PROMPT_VERSION,
                      usage={"input_tokens": response.input_tokens if response else None,
                             "output_tokens": response.output_tokens if response else None,
                             "prompt_utf8_bytes": prompt_bytes(messages)},
                      latency_ms={"generation": response.elapsed_ms if response else None,
                                  "end_to_end": (perf_counter() - started) * 1000})
        if self.trace:
            result["trace_id"] = self.trace({
                "model": self.client.model, "schema": VERSION, "prompt_version": PROMPT_VERSION,
                "messages_sha256": sha256(json.dumps(messages, ensure_ascii=False).encode()).hexdigest(),
                "messages": messages,
                "retrieval": {k: [{"chunk_id": h["chunk"]["chunk_id"], "rank": h.get("rank"), "rerank_rank": h.get("rerank_rank")} for h in hits[k]]
                              for k in ("bm25", "vector", "context")},
                "raw_response": response.content if response else None, "result": result,
                "rejected_statements": rejected, "failure": failure})
        return result
