"""Turn ranked evidence and a generation client into a single QA response."""

import json
from time import perf_counter

from .citation_validator import AnswerFormatError, CitationError, validate_anchor_answer, validate_legacy_automatic
from .context_builder import (COMPACT_PROMPT_VERSION, DEFAULT_TOP_K, LEGACY_PROMPT_VERSION, PROMPT_VERSION,
                              V2_PROMPT_VERSION, V3_PROMPT_VERSION, SOURCE_PROMPT_VERSION, EVIDENCE_PROMPT_VERSION, build_context, build_messages)
from .llm_client import GenerationError, prompt_bytes
from .qa_schema import COMPACT_SCHEMA_VERSION, EVIDENCE_SCHEMA_VERSION, LEGACY_SCHEMA_VERSION, SCHEMA_VERSION, SOURCE_SCHEMA_VERSION, V2_SCHEMA_VERSION, V3_SCHEMA_VERSION
from .grounded_answer import validate_source_answer
from .evidence_answer import validate_evidence_answer
from .fact_graph import validate_fact_graph
from .qa_display import build_display_response
from .question_coverage import plan_atomic_question, plan_question, plan_question_topics

def unique_json_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AnswerFormatError("Repeated output field")
        result[key] = value
    return result


def parse_answer(content):
    payload = json.loads(content, object_pairs_hook=unique_json_fields)
    return json.loads(payload, object_pairs_hook=unique_json_fields) if isinstance(payload, str) else payload


class QAService:
    def __init__(self, client, *, top_k=DEFAULT_TOP_K, question_planner=None):
        self.client, self.top_k = client, top_k
        self.schema_version = client.schema_version
        planners = {SCHEMA_VERSION: plan_question_topics, COMPACT_SCHEMA_VERSION: plan_atomic_question,
                    SOURCE_SCHEMA_VERSION: plan_atomic_question, EVIDENCE_SCHEMA_VERSION: plan_atomic_question}
        self.question_planner = question_planner or planners.get(self.schema_version, plan_question)
        self.prompt_version = {LEGACY_SCHEMA_VERSION: LEGACY_PROMPT_VERSION, V2_SCHEMA_VERSION: V2_PROMPT_VERSION,
                               V3_SCHEMA_VERSION: V3_PROMPT_VERSION,
                               SCHEMA_VERSION: PROMPT_VERSION, COMPACT_SCHEMA_VERSION: COMPACT_PROMPT_VERSION, SOURCE_SCHEMA_VERSION: SOURCE_PROMPT_VERSION, EVIDENCE_SCHEMA_VERSION: EVIDENCE_PROMPT_VERSION}[self.schema_version]

    def answer(self, question, ranked_hits, *, required_aspects=()):
        started = perf_counter()
        plan = None
        if self.schema_version != LEGACY_SCHEMA_VERSION:
            plan = self.question_planner(question, required_aspects)
            required_aspects = plan["aspects"]
        context = build_context(ranked_hits, top_k=self.top_k)
        if not question.strip() or not context:
            return self._result(build_display_response(empty_question=not question.strip()), started, None)
        messages = build_messages(question, context, version=self.prompt_version, required_aspects=required_aspects,
                                  topic_hints=plan.get("topic_hints", ()) if plan else ())
        response = None
        generation_ms = None
        try:
            response = self.client.generate(messages)
            payload = parse_answer(response.content)
            if self.schema_version == LEGACY_SCHEMA_VERSION:
                result = validate_legacy_automatic(payload, context)
            else:
                if self.schema_version == EVIDENCE_SCHEMA_VERSION:
                    result = validate_evidence_answer(payload, context, requirements=required_aspects, question=question)
                elif self.schema_version == SOURCE_SCHEMA_VERSION:
                    result = validate_source_answer(payload, context, requirements=required_aspects, question=question)
                elif self.schema_version == V2_SCHEMA_VERSION:
                    result = validate_anchor_answer(payload, context, required_aspects=required_aspects)
                else:
                    result = validate_fact_graph(payload, context, required_aspects=required_aspects, version=self.schema_version,
                                                 question=question)
                result["question_plan"] = {"aspects": plan["aspects"], "origin": plan["origin"],
                                           "analysis_status": "limited" if plan.get("needs_review") else "explicit_requirements",
                                           "limitation": plan.get("limitation")}
                if "topic_hints" in plan:
                    result["question_plan"]["topic_hints"] = plan["topic_hints"]
            result["failure"] = None
        except (GenerationError, AnswerFormatError, CitationError, json.JSONDecodeError) as error:
            if isinstance(error, GenerationError):
                kind, response, generation_ms = error.kind, error.generation, error.elapsed_ms
            else:
                kind = "citation" if isinstance(error, CitationError) else "output_format"
            result = build_display_response(failure={"kind": kind})
        return self._result(result, started, response, prompt_bytes(messages), generation_ms)

    def answer_with(self, question, retriever, *, required_aspects=()):
        started = perf_counter()
        hits = retriever.search(question, top_k=self.top_k)["context"] if question.strip() else []
        result = self.answer(question, hits, required_aspects=required_aspects)
        result["latency_ms"]["end_to_end"] = (perf_counter() - started) * 1000
        return result

    def _result(self, result, started, response, byte_count=None, generation_ms=None):
        return {"coverage_items": [], "citation_failures": [], "semantic_status": "not_applicable", "displayable": False, **result,
                "provider": self.client.provider, "model": self.client.model, "prompt_version": self.prompt_version,
                "schema_version": self.schema_version,
                "usage": {"input_tokens": response.input_tokens if response else None,
                          "output_tokens": response.output_tokens if response else None, "prompt_utf8_bytes": byte_count},
                "latency_ms": {"generation": generation_ms if generation_ms is not None else response.elapsed_ms if response else None,
                               "end_to_end": (perf_counter() - started) * 1000}}
