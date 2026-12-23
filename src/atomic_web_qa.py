"""Generate facts from original evidence, verify each, and assess coverage separately."""
import json
import re
from collections import Counter
from time import perf_counter

from .atomic_schema import VERSION, REVIEW_VERSION, SCHEMA, REVIEW_SCHEMA, PLAN_SCHEMA, PLANNED_REVIEW_SCHEMA, PLANNED_REVIEW_VERSION, INVENTORY_SCHEMA
from .atomic_evidence import bind_facts, source_warnings
from .context_builder import build_context, PROMPTS
from .citation_validator import AnswerFormatError, validate_shape
from .generated_web_qa import retrieved_references
from .llm_client import GenerationError, prompt_bytes
from .qa import parse_answer
from .qa_display import build_display_response
from .scoped_web_qa import SCOPE_MESSAGES, FAILURE_MESSAGES
from .web_followup_display import new_followup_claims
from .web_observability import provider_usage
from .source_coverage import coverage_items, selected_requirements, focused_sources, complete_source_guides
from .atomic_schema import SOURCE_COVERAGE_SCHEMA, MAX_REQUIREMENTS
from .atomic_review import decode_review, bind_coverage_sources
from .separated_review import review_separately

PROMPT_VERSION = "system-web-atomic-v1.21.0"


def messages_for(prompt, packet):
    if isinstance(packet.get('question'),str):
        packet={**packet,'question_parts':[part.strip() for part in
            re.split(r'[，,；;？?\n]+',packet['question']) if part.strip()]}
    system = (PROMPTS / prompt).read_text(encoding="utf-8")
    sources = (packet.get('evidence') or []) + (packet.get('sources') or [])
    if any(source.get('source_format', 'pdf') != 'pdf' for source in sources):
        system += '\n\n' + (PROMPTS / 'system_prompt_native_locations_v1.md').read_text(encoding='utf-8')
    return [{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(packet, ensure_ascii=False, separators=(",", ":"))}]


def model_sources(context):
    fields = ("evidence_id", "source_file", "pdf_pages", "text", "article_id", "section",
              "policy_version", "applicable_cohort", "effective_status", "issue_date", "attachment_status", 'section_path')
    return [{**{key: source.get(key) for key in fields},
             **({key: source.get(key) for key in ('source_format', 'source_locators', 'parsing_warnings')}
                if source.get('source_format', 'pdf') != 'pdf' else {})} for source in context.values()]


def unique_rows(rows, key, expected):
    counts = Counter(row[key] for row in rows)
    return {row[key]: row for row in rows if row[key] in expected and counts[row[key]] == 1}


def approved_facts(facts, review):
    checks = unique_rows(review["checks"], "fact_id", {f["fact_id"] for f in facts})
    accepted, decisions = [], []
    for fact in facts:
        check = checks.get(fact["fact_id"])
        supported = bool(check and check["entailed"] and not check["contradicted"]
                         and check["conditions_preserved"])
        decisions.append({"fact_id": fact["fact_id"], "validation_status": "supported" if supported else "unsupported",
                          "review": check})
        if supported and check['relevant']:
            accepted.append({**fact, "aspect_id": fact["requirement_ids"][0],
                "validation_status": "supported", "semantic_status": "supported",
                "support_methods": ["original_source_slice", "atomic_entailment_review"],
                "citations": [{**c, "semantic_status": "supported"} for c in fact["citations"]]})
    return accepted, decisions


def coverage_results(requirements, accepted, review):
    rows = unique_rows(review["coverage"], "requirement_id", {r["requirement_id"] for r in requirements})
    by_id = {fact["fact_id"]: fact for fact in accepted}
    results = []
    for requirement in requirements:
        rid = requirement["requirement_id"]
        row = rows.get(rid)
        reviewed_ids = row["fact_ids"] if row else []
        linked = [fact for fact in accepted if fact['fact_id'] in reviewed_ids or rid in fact['requirement_ids']]
        valid_ids = bool(reviewed_ids and len(reviewed_ids) == len(set(reviewed_ids))
                         and all(fid in by_id for fid in reviewed_ids))
        complete = bool(row and row["answered"] and valid_ids)
        not_applicable=bool(row and row.get('applicable') is False and rid.startswith('S'))
        results.append({"aspect_id": rid, "status": 'not_applicable' if not_applicable else "supported" if complete else "partial" if linked else "missing",
                        "fact_ids": [fact["fact_id"] for fact in linked],
                        "evidence_ids": list(dict.fromkeys(c["evidence_id"] for fact in linked for c in fact["citations"]))})
    return results


def audit_requirements(review, context):
    """Validate the source-derived inventory independently of the generator's labels."""
    rows=review['requirements']
    ids=[r['requirement_id'] for r in rows]
    if not rows or len(rows)>MAX_REQUIREMENTS or len(ids)!=len(set(ids)):
        raise AnswerFormatError('Invalid independent coverage inventory')
    for row in rows:
        if len(row['requirement_id'])>64 or len(row['label'])>160 or not set(row['evidence_ids'])<=set(context):
            raise AnswerFormatError('Invalid inventory source or label')
    return [{'requirement_id':r['requirement_id'],'label':r['label']} for r in rows]


def source_plan_requirements(plan, context):
    rows=plan['source_plans']
    if len(rows)!=len(context) or {r['evidence_id'] for r in rows}!=set(context):
        raise AnswerFormatError('Incomplete source planning inventory')
    topics={}
    for row in rows:
        for label in row['requirements']:
            if len(label)>160:raise AnswerFormatError('Planning label too long')
            topics.setdefault(label,[]).append(row['evidence_id'])
    return [{'requirement_id':f'P{i}','label':label} for i,label in enumerate(list(topics)[:24],1)]


def question_gaps(review, question, context, requirements):
    """Only the user's own words may label a missing question; no unchecked policy prose."""
    gaps=[]
    labels={r['label'] for r in requirements}
    for item in review.get('question_gaps',[])[:12]:
        quote=item['question_quote'].strip()
        if not 4<=len(quote)<=160 or quote not in question or quote in labels:
            continue
        ids=item['evidence_ids']
        if not set(ids)<=set(context):continue
        rid=f'U{len(requirements)+1}'
        while any(r['requirement_id']==rid for r in requirements):rid+='x'
        requirements.append({'requirement_id':rid,'label':quote});labels.add(quote)
        gaps.append({'requirement_id':rid,'answered':False,'recoverable':bool(item['recoverable'] and ids),
                     'fact_ids':[],'reason':'用户明确询问的这一部分尚未回答；只依据本次来源补充。', 'evidence_ids':ids})
    return gaps


def merge_requirements(planned, generated):
    """A blind plan adds minimum coverage; it must not prohibit other supported answers."""
    planned_ids = {row['requirement_id'] for row in planned}
    return list(planned) + [row for row in generated if row['requirement_id'] not in planned_ids]


def source_answer(citations, previous_claims=()):
    from .source_locations import source_location_label
    if not citations:
        return None
    valid = {(c['chunk_id'], c['quote']): c for c in citations}
    mapped = []
    for fact in previous_claims:
        if fact.get('semantic_status') != 'supported' or fact.get('validation_status') != 'supported':
            continue
        for cite in fact.get('citations', []):
            if (cite['chunk_id'], cite['quote']) in valid:
                mapped.append((fact['text'], valid[(cite['chunk_id'], cite['quote'])]))
    if not mapped:
        mapped = [('', c) for c in {(c['chunk_id'], tuple(c['pdf_pages'])): c for c in citations}.values()]
    claims = [{"fact_id": f"SOURCE{i}", "aspect_id": "source",
        "text": (f'上一答“{text}”的出处：' if text else '出处：')
                + (f"{c['source_file']}，PDF物理第{'、'.join(map(str, c.get('verified_pdf_pages') or c['pdf_pages']))}页"
                   if c.get('source_format', 'pdf') == 'pdf' else f"{c['source_file']}，{source_location_label(c)}")
                + (f"，{c['article_id']}" if c.get("article_id") else "") + "。",
        "validation_status": "supported", "semantic_status": "supported",
        "support_methods": ["verified_source_metadata"], "citations": [c]}
        for i, (text, c) in enumerate(mapped, 1)]
    return build_display_response(claims=claims)


class AtomicWebQA:
    def __init__(self, client, reviewer, trace=None, planner=None, source_inventory=None, separate_review=False, scope_first=False, quoted_truth=False):
        self.client, self.reviewer, self.trace, self.planner = client, reviewer, trace, planner
        self.source_inventory=source_inventory
        if scope_first and not separate_review:
            raise ValueError('Scope-first coverage requires independent entailment review')
        self.scope_first = bool(scope_first)
        self.quoted_truth = bool(quoted_truth)
        self.separate_review=bool(separate_review and (planner or source_inventory or scope_first))

    def answer(self, question, query, history, hits, *, started=None, previous_citations=(), conversation=None):
        start = started if started is not None else perf_counter()
        context = build_context(hits["context"], top_k=20)
        guided=bool(self.planner or self.source_inventory or self.scope_first)
        review_schema=PLANNED_REVIEW_SCHEMA if guided else REVIEW_SCHEMA
        review_prompt='system_prompt_web_atomic_review_compact_v3.md' if guided else 'system_prompt_web_atomic_review_v2.md'
        conversation = conversation or {}
        intent = conversation.get("question", question)
        action = conversation.get("action", "new_topic")
        messages, review_messages, responses, rejected = [], [], [], []
        raw, raw_review, stage, attempts = None, None, "answer_generation", 0
        usage_incomplete = False
        plan_messages, raw_plan, planned_requirements, coverage_guides = [], None, None, None
        inventory_messages,inventory_hints,inventory_failure=[],None,None
        repair_trace = None
        review_records, coverage_errors = [], []
        scope_record = {}
        phase_times = {}
        def measured(client, messages, label):
            began = perf_counter()
            try:
                return client.generate(messages)
            finally:
                phase_times[label] = phase_times.get(label, 0) + (perf_counter()-began)*1000

        def perform_review(messages):
            nonlocal attempts, usage_incomplete
            def call(request):
                nonlocal attempts
                attempts+=1
                response=measured(self.reviewer, request, ('supplement_' if repair_trace else '') + (review_records[-1]['stage'] if self.separate_review else 'truth_and_coverage'))
                responses.append(response)
                return response
            if not self.separate_review:
                response=call(messages)
                review=parse_answer(response.content);validate_shape(review,review_schema)
                return decode_review(review) if guided else review,response.content
            review,error=review_separately(json.loads(messages[1]['content']),call,messages_for,review_records)
            if error:
                coverage_errors.append(error.kind if isinstance(error,GenerationError) else 'invalid_coverage_output')
                metadata=getattr(error,'generation',None)
                if metadata:responses.append(metadata)
                if isinstance(error,GenerationError) and (metadata is None or metadata.input_tokens is None):
                    usage_incomplete=True
                    if provider_usage.get() is not None:provider_usage.get()['generation_unknown']=True
            return review,json.dumps(review,ensure_ascii=False)
        result = source_answer(previous_citations, conversation.get('source_claims', ())) if action == "source" else None
        try:
            if result is None and not context:
                result = build_display_response()
            elif result is None:
                if self.source_inventory and not self.scope_first:
                    inventory_messages=messages_for('system_prompt_source_inventory_v1.md',{'evidence':[
                        {**s,'chunk_id':context[s['evidence_id']]['chunk_id']} for s in model_sources(context)]})
                    try:
                        response=measured(self.source_inventory, inventory_messages, 'source_inventory')
                        responses.append(response);attempts+=getattr(response,'provider_requests',1)
                        inventory_hints=parse_answer(response.content);validate_shape(inventory_hints,INVENTORY_SCHEMA)
                    except (GenerationError,AnswerFormatError,ValueError,OSError) as error:
                        metadata=getattr(error,'generation',None)
                        if metadata:
                            responses.append(metadata);attempts+=getattr(metadata,'provider_requests',0)
                        inventory_failure=error.kind if isinstance(error,GenerationError) else 'inventory_unavailable'
                        usage_incomplete=bool(isinstance(error,GenerationError) and (metadata is None or metadata.input_tokens is None))
                        if usage_incomplete and provider_usage.get() is not None:provider_usage.get()['generation_unknown']=True
                if self.scope_first:
                    from .coverage_scope import freeze_scope
                    stage = 'coverage_scope'
                    def scope_call(request):
                        nonlocal attempts
                        attempts += 1
                        response = measured(self.reviewer, request, 'coverage_scope')
                        responses.append(response)
                        return response
                    planned_requirements, coverage_guides = freeze_scope(intent, model_sources(context),
                        scope_call, messages_for, scope_record)
                elif self.planner:
                    stage='coverage_planning'
                    items = coverage_items(context, inventory_hints) if self.source_inventory else None
                    plan_messages=messages_for('system_prompt_web_source_coverage_v1.md' if items else
                        'system_prompt_web_atomic_plan_v2.md', {
                        'question':intent,'evidence':model_sources(context),
                        **({'items': items} if items else {})})
                    attempts+=1
                    response=measured(self.planner, plan_messages, 'coverage_planning')
                    responses.append(response);raw_plan=response.content
                    plan=parse_answer(raw_plan);validate_shape(plan,SOURCE_COVERAGE_SCHEMA if items else PLAN_SCHEMA)
                    if plan['scope']=='IN_SCOPE':
                        if items:
                            planned_requirements, coverage_guides = selected_requirements(plan, items)
                            planned_requirements, coverage_guides = complete_source_guides(
                                context, inventory_hints, planned_requirements, coverage_guides)
                        else:
                            planned_requirements=source_plan_requirements(plan,context)
                elif self.source_inventory:
                    # Retrieval already bounds the sources. Cached hints remain unverified
                    # coverage targets; an online relevance planner is not required.
                    planned_requirements, coverage_guides = complete_source_guides(
                        context, inventory_hints, [],
                        [{'evidence_id': eid} for eid in context])
                generation_sources = ([source for source in model_sources(context)
                    if source['evidence_id'] in set(scope_record.get('generation_evidence_ids', []))]
                    if self.scope_first else focused_sources(model_sources(context), coverage_guides))
                selected_ids = {source['evidence_id'] for source in generation_sources}
                generation_hints = ({'source_plans': [row for row in inventory_hints['source_plans']
                                     if row['evidence_id'] in selected_ids]} if inventory_hints else None)
                messages = messages_for("system_prompt_web_atomic_v1.md", {
                    "question": question, "resolved_question": intent, "history": history,
                    "evidence": generation_sources, 'coverage_plan':planned_requirements if self.planner or self.scope_first else None,
                    'source_inventory':None if coverage_guides else generation_hints, 'coverage_guides': coverage_guides})
                if self.quoted_truth:
                    messages[0]['content'] += '\n\n' + (PROMPTS / 'system_prompt_fact_fidelity_v1.md').read_text(encoding='utf-8')
                stage = 'answer_generation'
                attempts += 1
                response = measured(self.client, messages, 'answer_generation')
                responses.append(response); raw = response.content
                payload = parse_answer(raw); validate_shape(payload, SCHEMA)
                if planned_requirements and payload['scope']=='IN_SCOPE':
                    payload={**payload,'requirements':merge_requirements(planned_requirements, payload['requirements'])}
                if payload["scope"] in SCOPE_MESSAGES:
                    result = build_display_response()
                    boundary = ("现有资料暂不足以确认这项要求，请补充相关文件或具体通知。"
                                if payload["scope"] == "UNCERTAIN" else SCOPE_MESSAGES[payload["scope"]])
                    result.update(answer=boundary, scope_status=payload["scope"], evidence_status=None)
                else:
                    facts, rejected = bind_facts(payload, context)
                    requirements = planned_requirements if self.separate_review and planned_requirements else payload['requirements']
                    review = {"checks": [], "coverage": []}
                    if facts:
                        stage = "grounding_review"
                        review_messages = messages_for(review_prompt, {
                            "question": intent, "requirements": requirements,
                            "facts": [{"fact_id": f["fact_id"], "text": f["text"], "requirement_ids": f["requirement_ids"],
                                       "citations": [{"evidence_id": c["evidence_id"]} for c in f["citations"]]} for f in facts],
                            "sources": model_sources(context), 'coverage_targets': coverage_guides,
                            **({'fixed_scope': True} if self.scope_first else {}),
                            **({'quoted_truth': True} if self.quoted_truth else {})})
                        review,raw_review=perform_review(review_messages)
                        if guided:review=bind_coverage_sources(review,coverage_guides,facts)
                        if not guided:requirements = audit_requirements(review, context)
                    stage = "answer_validation"
                    accepted, decisions = approved_facts(facts, review)
                    gaps=question_gaps(review,question,context,requirements) if guided else []
                    repair = [r for r in review['coverage']+gaps if not r['answered'] and r['recoverable']
                              and r.get('applicable',True)]
                    repair_trace = None
                    generated_count = len(payload['facts'])
                    if repair and (accepted or self.quoted_truth and facts):
                        # A successful evaluation may request one explicit supplement, never retry an unknown call.
                        stage = 'coverage_supplement'
                        supplement_messages = messages_for('system_prompt_web_atomic_v1.md', {
                            'question': question, 'resolved_question': intent, 'evidence': model_sources(context),
                            'coverage_guides': coverage_guides,
                            'repair_context': {'requirements': requirements, 'missing': repair,
                                               'accepted_facts': [{'fact_id': f['fact_id'], 'text': f['text']} for f in accepted],
                                               'rejected_facts': [{'text':f['text'],'check':next((c for c in review['checks'] if c['fact_id']==f['fact_id']),{})}
                                                                  for f in facts if f not in accepted]}})
                        if self.quoted_truth:
                            supplement_messages[0]['content'] += '\n\n' + (PROMPTS / 'system_prompt_fact_fidelity_v1.md').read_text(encoding='utf-8')
                        repair_trace = {'generation_messages': supplement_messages}
                        try:
                            attempts += 1
                            response = measured(self.client, supplement_messages, 'coverage_supplement')
                            responses.append(response)
                            repair_trace['provider_raw_response']=response.content
                            extra = parse_answer(response.content); validate_shape(extra, SCHEMA)
                            generated_count += len(extra['facts'])
                            if extra['scope'] != 'IN_SCOPE':raise AnswerFormatError('Invalid supplement scope')
                            extra={**extra,'requirements':requirements}
                            for f in extra['facts']:f['fact_id'] = 'R_' + f['fact_id']
                            extra_facts, extra_rejected = bind_facts(extra, context)
                            rejected.extend(extra_rejected)
                            combined = accepted + extra_facts
                            seen_text = set()
                            combined = [f for f in combined if not (f['text'] in seen_text or seen_text.add(f['text']))]
                            supplement_review = messages_for(review_prompt, {
                                'question': intent, 'requirements': requirements,
                                'facts': [{'fact_id': f['fact_id'], 'text': f['text'], 'requirement_ids': f['requirement_ids'],
                                           'citations': [{'evidence_id': c['evidence_id']} for c in f['citations']]} for f in combined],
                                'sources': model_sources(context), 'coverage_targets': coverage_guides,
                                **({'fixed_scope': True} if self.scope_first else {}),
                                **({'quoted_truth': True} if self.quoted_truth else {})})
                            next_review,_ = perform_review(supplement_review)
                            if guided:next_review=bind_coverage_sources(next_review,coverage_guides,combined)
                            next_requirements = requirements if guided else audit_requirements(next_review, context)
                            accepted, decisions = approved_facts(combined, next_review)
                            review = next_review
                            requirements = next_requirements
                            if guided:question_gaps(review,question,context,requirements)
                            repair_trace.update(raw_response=extra, review_messages=supplement_review, raw_review=next_review)
                        except (GenerationError, AnswerFormatError, ValueError, KeyError) as error:
                            metadata = getattr(error, 'generation', None)
                            if metadata:responses.append(metadata)
                            usage_incomplete = usage_incomplete or isinstance(error, GenerationError) and metadata is None and error.kind in {
                                'timeout','transport_error','usage_unavailable','provider_response_invalid'}
                            usage = provider_usage.get()
                            if usage is not None and isinstance(error, GenerationError):usage['generation_unknown'] = True
                            repair_trace['failure'] = error.kind if isinstance(error, GenerationError) else 'invalid_supplement'
                            # Keep the already verified first-pass answer, with its original gaps.
                    scope_filtered = []
                    if self.scope_first and scope_record.get('answer_mode') == 'focused' and not coverage_errors:
                        used = {fid for row in review['coverage'] for fid in row['fact_ids']}
                        if self.quoted_truth:
                            from .coverage_scope import support_inside_scope
                            used.update(check['fact_id'] for check in review['checks']
                                if check['entailed'] and support_inside_scope(check,coverage_guides))
                        if used:
                            scope_filtered = [fact['fact_id'] for fact in accepted if fact['fact_id'] not in used]
                            accepted = [fact for fact in accepted if fact['fact_id'] in used]
                    if action == "more":
                        accepted = new_followup_claims(accepted, conversation.get("previously_answered", history))
                    coverage = coverage_results(requirements, accepted, review)
                    cited_ids = {c["evidence_id"] for fact in accepted for c in fact["citations"]}
                    result = build_display_response(claims=accepted, coverage=coverage, decisions=decisions,
                        requirements=[{"aspect_id": r["requirement_id"], "aspect": r["label"]} for r in requirements],
                        warnings=source_warnings({eid: context[eid] for eid in cited_ids}), failures=rejected)
                    rejected.extend({"fact_id": d["fact_id"], "reason": "semantic_review"}
                                    for d in decisions if d["validation_status"] != "supported")
                    result["validation_summary"] = {"generated": generated_count, "accepted": len(accepted), "rejected": len(rejected)}
                    result['answer_scope_filtered'] = scope_filtered
                    result['coverage_supplement'] = {'attempted': bool(repair_trace),
                        'failure': repair_trace.get('failure') if repair_trace else None, 'maximum_rounds': 1}
                    result['coverage_item_failures']=review.get('coverage_validation_failures',[])
            result.setdefault("scope_status", "IN_SCOPE")
            result.setdefault("evidence_status", "ANSWERED" if result["status"] == "answered" else
                              "PARTIAL" if result["claims"] else "VALIDATION_BLOCKED" if rejected else "INSUFFICIENT_EVIDENCE")
            result["generation_state"] = "completed"
            if self.separate_review:
                from .model_contract import VERSION as REVIEW_CONTRACT
                result['review_contract'] = REVIEW_CONTRACT
                if self.scope_first:
                    from .coverage_scope import VERSION as SCOPE_CONTRACT
                    result['review_contract'] = SCOPE_CONTRACT
                    result['scope_sha256'] = scope_record.get('scope_sha256')
                result['review_mode']='separate_entailment_and_coverage'
                if self.quoted_truth:
                    from .faithful_entailment import VERSION as TRUTH_CONTRACT
                    result['truth_contract'] = TRUTH_CONTRACT
                result['coverage_review_failures']=coverage_errors
                if coverage_errors:result['warnings'].append('事实已核验，完整性核验未完成，回答可能有遗漏。')
            if self.source_inventory:result['source_inventory_status']='not_used_scope_first' if self.scope_first else 'unavailable' if inventory_failure else 'available'
        except (GenerationError, AnswerFormatError, ValueError, KeyError) as error:
            metadata = getattr(error, "generation", None)
            if metadata:
                responses.append(metadata)
            usage_incomplete = usage_incomplete or isinstance(error, GenerationError) and metadata is None and error.kind in {
                'timeout','transport_error','usage_unavailable','provider_response_invalid'}
            kind = error.kind if isinstance(error, GenerationError) else "invalid_generated_output"
            result = build_display_response(failure={"kind": kind, "stage": stage})
            result.update(scope_status=None, evidence_status="GENERATION_FAILED", generation_state="failed",
                          failure_message=FAILURE_MESSAGES.get(kind, "这次没能生成回答，请稍后再试。"))
        if result.get("failure") or result.get("evidence_status") == "VALIDATION_BLOCKED":
            result["retrieved_references"] = retrieved_references(context)
        result["citations"] = list({(c["chunk_id"], c["quote_start"], c["quote_end"]): c
                                     for c in result["citations"]}.values())
        def total(field):
            values = [getattr(r, field) for r in responses]
            return sum(values) if not usage_incomplete and all(type(v) is int for v in values) else None
        result.update(answer_mode="narrative", model=self.client.model, provider=self.client.provider,
            schema_version=VERSION, prompt_version=PROMPT_VERSION,
            answer_origin="model_generated" if responses and result.get("claims") else "program_boundary",
            usage={"input_tokens": total("input_tokens"), "output_tokens": total("output_tokens"),
                   "generation_requests": attempts, "prompt_utf8_bytes": prompt_bytes(messages)},
            latency_ms={**hits.get("timing_ms", {}), **{key: round(value, 2) for key, value in phase_times.items()}, "generation": sum(r.elapsed_ms or 0 for r in responses),
                        "end_to_end": (perf_counter() - start) * 1000})
        if self.trace:
            result["trace_id"] = self.trace({"messages": messages, "review_messages": review_messages,
                'plan_messages':plan_messages,'raw_plan':raw_plan,
                'inventory_messages':inventory_messages,'inventory_failure':inventory_failure,'inventory_hints':inventory_hints,
                "review_schema_version": PLANNED_REVIEW_VERSION if guided else REVIEW_VERSION, "raw_response": raw, "raw_review": raw_review,
                "rejected_facts": rejected, "result": result,
                'separate_review_records':review_records, 'source_scope': scope_record,
                "coverage_supplement": repair_trace,
                "retrieval": {name: [h["chunk"]["chunk_id"] for h in hits.get(name) or []]
                              for name in ("bm25", "vector", "reranked", "context")}})
        return result
