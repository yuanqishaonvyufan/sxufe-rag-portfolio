"""Generate the displayed answer, then check it against request-local source facts.

The old option-selector protocol remains available for historical replay. This
path never substitutes copied options for a failed natural-language response.
"""
from collections import Counter
import json
import re
from time import perf_counter
from hashlib import sha256

from .citation_validator import (AnswerFormatError, validate_shape, body_numeric_facts,
    numeric_facts, reversed_qualifier, has_unverified_reference, drops_policy_bound_qualifier)
from .context_builder import build_context, PROMPTS
from .grounded_answer import source_conflicts
from .llm_client import GenerationError, prompt_bytes, MESSAGE_OVERHEAD_RESERVE
from .narrative_qa import bound_citations, validate_payload
from .qa import parse_answer
from .qa_schema import STRING, array_schema, object_schema
from .qa_source_limits import academic_policy_gap
from .qa_display import build_display_response, public_citation
from .question_coverage import plan_atomic_question
from .scoped_web_qa import SCOPE_MESSAGES, FAILURE_MESSAGES, scoped_result
from .web_answer_options import (
    PROPOSAL_SCHEDULE_ASPECT, answer_options, misstates_proposal_duration, proposal_schedule_key, proposal_schedule_qualified,
)
from .web_followup_display import new_followup_claims
from .web_observability import provider_usage

VERSION="qa-web-generated-v1.0.0"
PROMPT_VERSION = "system-web-generated-v1.3.0"
LEGACY_REVIEW_VERSION = "qa-web-grounding-v1.0.0"
REVIEW_VERSION = "qa-web-grounding-v1.1.0"
SCHEMA={"type":"object","properties":{
    "scope":{"type":"string","enum":["IN_SCOPE","OUT_OF_SCOPE","UNCERTAIN"]},
    "evidence_status":{"type":"string","enum":["ANSWERED","PARTIAL","INSUFFICIENT_EVIDENCE"]},
    "paragraphs":{"type":"array","items":{"type":"object","properties":{
        "text":{"type":"string"},"fact_ids":{"type":"array","items":{"type":"integer"}}},
        "required":["text","fact_ids"],"additionalProperties":False}},
    "unanswered_aspect_ids":{"type":"array","items":{"type":"string"}}},
    "required":["scope","evidence_status","paragraphs","unanswered_aspect_ids"],"additionalProperties":False}
REVIEW_STATUS = {"type": "string", "enum": ["supported", "unsupported", "incomplete", "irrelevant", "conflict"]}
LEGACY_REVIEW_SCHEMA = object_schema(
    reviews=array_schema(object_schema(index={"type": "integer"}, status=REVIEW_STATUS, reason=STRING)),
)
REVIEW_ITEM_SCHEMA = object_schema(paragraph_id=STRING, status=REVIEW_STATUS, reason=STRING)
REVIEW_SCHEMA = object_schema(reviews=array_schema(REVIEW_ITEM_SCHEMA))

def unique_citations(items):
    return list({(c["evidence_id"],c["quote_source"],c["quote_start"],c["quote_end"],
                  (c.get("structured_table_row") or {}).get("record_id")):c
                 for item in items for c in item["citations"]}.values())

def paragraph_errors(text, facts, context):
    citations=unique_citations(facts)
    if not text.strip() or len(text)>1200:
        return ["paragraph_length"]
    if has_unverified_reference(text,{c.get("article_id") for c in citations}):
        return ["unverified_reference"]
    # Use selected atomic facts, not all numbers elsewhere in a large cited chunk.
    numbers=set().union(*(numeric_facts(f["text"]) for f in facts))
    # Endpoint restatements are allowed only for an explicit min/max phrase.
    for values,unit in list(numbers):
        if len(values)>1:
            if re.search(r"最长|最多|至多",text):numbers.add(((max(values),),unit))
            if re.search(r"最短|最少|至少",text):numbers.add(((min(values),),unit))
    if body_numeric_facts(text,citations)-numbers:
        return ["numeric_support_mismatch"]
    if re.search(r"(?:知识库|现有资料|资料中|资料).{0,5}(?:未收录|未包含|不存在|没有收录)",text):
        return ["unverified_corpus_absence"]
    if not citations:
        return ["missing_source_citations"]
    if misstates_proposal_duration(text, citations):
        return ["proposal_stage_duration_unverified"]
    schedule = proposal_schedule_key(text)
    if schedule:
        source_schedules = [fact["text"] for fact in facts if proposal_schedule_key(fact["text"])]
        matching = [source for source in source_schedules if proposal_schedule_key(source) == schedule]
        if source_schedules and not matching:
            return ["proposal_schedule_mismatch"]
        if any(proposal_schedule_qualified(source) for source in matching) and not proposal_schedule_qualified(text):
            return ["policy_qualifier_omitted"]
    if (re.search(r"必须在[^。；]{0,20}(?:年|月)[^。；]{0,30}(?:完成|满足)",text)
            and any("可以在" in f["text"] for f in facts)
            and not any("必须在" in f["text"] for f in facts)):
        return ["permission_changed_to_obligation"]
    if (re.search(r"以[^。；]{0,30}(?:为准|优先)|(?:两份|两者|两种文件)[^。；]{0,15}同时遵循",text)
            and not any(text.strip() in f["text"] for f in facts)):
        return ["unverified_policy_precedence"]
    if re.search(r"分散.{0,3}或.{0,3}分段|集中(?:实践)?[或/]分段",text):
        return ["mixed_practice_organization"]
    if drops_policy_bound_qualifier(text, facts):
        return ["policy_qualifier_omitted"]
    if reversed_qualifier(text,citations):
        return ["qualifier_support_mismatch"]
    if any(source_conflicts(c,context) for c in citations):
        return ["unresolved_source_conflict"]
    return []

def paragraph_candidates(paragraphs,options,context):
    """Keep supported independent model sentences when another sentence fails."""
    candidates,rejected=[],[]
    for p in paragraphs:
        ids=p["fact_ids"]
        if not ids or len(set(ids))!=len(ids) or any(key not in options for key in ids):
            rejected.append({"text":p["text"],"reasons":["missing_or_unknown_fact"]});continue
        facts=[options[key] for key in ids]
        errors=paragraph_errors(p["text"],facts,context)
        parts=re.findall(r"[^。]+(?:。|$)",p["text"]) if errors else [p["text"]]
        kept=False
        for text in parts:
            errors=paragraph_errors(text,facts,context)
            if not kept and re.match(r"^(?:这一|该|上述|这些|其|这意味着|因此|此项)",text.strip()):
                errors=["orphaned_reference"]
            if errors:rejected.append({"text":text,"reasons":errors})
            else:
                candidates.append({"text":text.strip(),"fact_ids":ids});kept=True
    return candidates,rejected


def prepare_messages(question,query,history,context,aspects,client,*,action="new_topic"):
    ranked = answer_options(context, query).values()
    if any(aspect["aspect"] == PROPOSAL_SCHEDULE_ASPECT for aspect in aspects):
        ranked = sorted(ranked, key=lambda item: item.get("required_aspect") != PROPOSAL_SCHEDULE_ASPECT)
    options = dict(enumerate(ranked, 1))
    facts=[{"id":key,"text":item["text"],
            "evidence_ids":list(dict.fromkeys(c["evidence_id"] for c in item["citations"]))}
           for key,item in options.items()]
    sources={eid:{key:source.get(key) for key in ("source_file","chapter","section","policy_version",
              "applicable_cohort","issue_date","effective_status","effective_status_note","attachment_status","pdf_pages")} for eid,source in context.items()}
    data={"question":question,"resolved_question":query,"history":history,"required_aspects":aspects,
          "verified_facts":facts,"sources":sources,"conversation_action":action}
    system = (PROMPTS/"system_prompt_web_generated_v1_3.md").read_text(encoding="utf8")
    if any((s.get("effective_status_note") or "").startswith(("历史批次，", "通知正文适用于")) for s in sources.values()):
        system += "\n校内图像采集、放假、双选会、职业咨询、心理测查和就业调查都属于服务范围。按来源元数据区分通知落款、适用届别和办理日期。若集中日期已过，只说明原通知的历史安排，不许表示仍可办理。原件未附附件时不得补出场次、预约名额或后续日期。不要提供初始口令、银行账号或内部人员名单。"
    def messages():
        return [{"role":"system","content":system},
                {"role":"user","content":json.dumps(data,ensure_ascii=False,separators=(",",":"))}]
    while facts and prompt_bytes(messages())+MESSAGE_OVERHEAD_RESERVE>client.max_input_tokens:
        options.pop(facts.pop()["id"])
    return messages(),options

def review_messages(question,query,paragraphs,options):
    used={key for p in paragraphs for key in p["fact_ids"]}
    sources={}
    facts={}
    for key in used:
        refs=[]
        for c in options[key]["citations"]:
            eid=c["evidence_id"]
            sources[eid]={field:c.get(field) for field in ("source_file","article_id","policy_version","applicable_cohort")}
            refs.append(eid)
        facts[key]={"text":options[key]["text"],"source_refs":list(dict.fromkeys(refs))}
    # The atomic fact text was already obtained by programmatic source/table proof.
    # Shared metadata avoids repeating the entire table for each credit cell.
    return [{"role":"system","content":(PROMPTS/"system_prompt_web_grounding_v1_1.md").read_text(encoding="utf8")},
            {"role":"user","content":json.dumps({"question":question,"resolved_question":query,
                "paragraphs":paragraphs,"facts":facts,"sources":sources},ensure_ascii=False,separators=(",",":"))}]

def checked_reviews(content, paragraph_ids):
    """Bind only unambiguous review rows to the submitted paragraphs."""
    payload = parse_answer(content)
    if not isinstance(payload, dict) or set(payload) != {"reviews"} or not isinstance(payload["reviews"], list):
        raise AnswerFormatError("Invalid review envelope")
    expected = set(paragraph_ids)
    rows = [item for item in payload["reviews"] if isinstance(item, dict)
            and isinstance(item.get("paragraph_id"), str) and item["paragraph_id"] in expected]
    occurrences = Counter(item["paragraph_id"] for item in rows)
    reviews = {}
    for item in rows:
        key = item["paragraph_id"]
        if occurrences[key] != 1:
            continue
        try:
            validate_shape(item, REVIEW_ITEM_SCHEMA)
        except AnswerFormatError:
            continue
        reviews[key] = item["status"]
    if not reviews:
        raise AnswerFormatError("No usable paragraph reviews")
    return reviews

def retain_proposal_schedule(question, aspects, options, claims):
    aspect = next((a for a in aspects if a["aspect"] == PROPOSAL_SCHEDULE_ASPECT), None)
    if aspect is None or not claims:
        return None
    only_duration = re.search(r"答辩.{0,8}(?:持续时间|时长|多久|多长时间|几分钟|多少分钟)", question)
    if only_duration and not re.search(r"完成|开题时间|何时|期限|截止|什么时候", question):
        return None
    choices = [item for item in options.values() if item.get("required_aspect") == PROPOSAL_SCHEDULE_ASPECT]
    schedules = {proposal_schedule_key(item["text"]) for item in choices}
    if len(schedules) != 1 or None in schedules:
        return None
    schedule = schedules.pop()
    cited_ids = {c["evidence_id"] for claim in claims for c in claim["citations"]}
    source = next((item for item in choices if any(c["evidence_id"] in cited_ids for c in item["citations"])), None)
    if source is None:
        return None
    source_ids = {c["evidence_id"] for c in source["citations"]}
    covered = any(proposal_schedule_key(claim["text"]) == schedule
                  and (not proposal_schedule_qualified(source["text"]) or proposal_schedule_qualified(claim["text"]))
                  and any(c["evidence_id"] in source_ids for c in claim["citations"]) for claim in claims)
    if not covered:
        claims.append({
            "fact_id": "S_proposal_schedule", "aspect_id": aspect["aspect_id"],
            "text": "**开题完成时间（原文依据）**\n" + source["text"],
            "citations": source["citations"], "semantic_status": "supported", "validation_status": "supported",
            "support_methods": ["verified_source_option"],
        })
    return aspect["aspect_id"]


def retrieved_references(context):
    references = []
    for evidence_id in context:
        citations, _ = bound_citations([evidence_id], context)
        if citations:
            references.append(public_citation(citations[0]))
        if len(references) == 3:
            break
    return references


class GeneratedWebQA:
    def __init__(self,client,reviewer,trace=None):
        self.client,self.reviewer,self.trace=client,reviewer,trace

    def answer(self,question,query,history,hits,*,started=None,previous_citations=(),conversation=None):
        start=started if started is not None else perf_counter()
        context=build_context(hits["context"],top_k=10)
        intent=(conversation or {}).get("question",question)
        action = (conversation or {}).get("action", "new_topic")
        aspects=plan_atomic_question(intent)["aspects"]
        policy_gap = academic_policy_gap(question, intent, context)
        messages, options = ([], {}) if policy_gap else prepare_messages(
            question, intent, history, context, aspects, self.client, action=action)
        responses=[];raw=None;review_raw=None;review_data=None;rejected=[];attempts=0
        stage = "answer_generation"
        try:
            if policy_gap:
                result = {**build_display_response(), "answer": policy_gap, "draft_answer": policy_gap,
                          "scope_status": "IN_SCOPE", "evidence_status": "INSUFFICIENT_EVIDENCE",
                          "generation_state": "completed"}
            elif conversation and conversation["action"]=="source":
                payload={"scope":"IN_SCOPE","evidence_status":"ANSWERED","statements":[],
                         "selected_option_ids":[],"unanswered_aspect_ids":[],"cite_previous_answer":True}
                result=scoped_result(payload,context,aspects,query,{},previous_citations)
            else:
                attempts+=1
                response=self.client.generate(messages);responses.append(response);raw=response.content
                payload=parse_answer(raw);validate_shape(payload,SCHEMA)
                if payload["scope"] in SCOPE_MESSAGES:
                    result={**build_display_response(),"answer":SCOPE_MESSAGES[payload["scope"]],
                            "scope_status":payload["scope"],"evidence_status":None}
                else:
                    if len(payload["paragraphs"])>24:
                        raise AnswerFormatError("Too many answer paragraphs")
                    candidates,rejected=paragraph_candidates(payload["paragraphs"],options,context)
                    for index, paragraph in enumerate(candidates, 1):
                        paragraph["paragraph_id"] = f"P{index:02}"
                    reviews={}
                    if candidates:
                        stage = "grounding_review"
                        review_data=review_messages(question,intent,candidates,options)
                        attempts+=1
                        response=self.reviewer.generate(review_data);responses.append(response);review_raw=response.content
                        reviews=checked_reviews(review_raw, (p["paragraph_id"] for p in candidates))
                    stage = "answer_validation"
                    claims=[]
                    for i,p in enumerate(candidates):
                        review_status = reviews.get(p["paragraph_id"], "review_unavailable")
                        if review_status != "supported":
                            rejected.append({"text":p["text"],"reasons":["grounding_"+review_status]});continue
                        claims.append({"fact_id":f"G{i+1:02}","aspect_id":"answer","text":p["text"],
                            "citations":unique_citations([options[key] for key in p["fact_ids"]]),
                            "semantic_status":"supported","validation_status":"supported",
                            "support_methods":["source_fact_binding","numeric_qualifier_checks","model_entailment_review"]})
                    model_claim_count = len(claims)
                    covered_schedule = retain_proposal_schedule(intent, aspects, options, claims)
                    if action == "more":
                        claims = new_followup_claims(claims, conversation.get("previously_answered", history))
                    supplemental_count = sum(claim["fact_id"] == "S_proposal_schedule" for claim in claims)
                    known = {a["aspect_id"] for a in aspects}
                    missing = list(dict.fromkeys(aid for aid in payload["unanswered_aspect_ids"]
                                                  if aid in known and aid != covered_schedule))
                    result=validate_payload({"statements":[],"unanswered_aspect_ids":missing},context,aspects,intent,
                                            approved=claims,rejections=rejected,infer_notice_limits=bool(claims))
                    result.pop("rejected_statements",None)
                    result["validation_summary"]["generated"] = model_claim_count + result["validation_summary"]["rejected"]
                    result["validation_summary"]["accepted"] -= supplemental_count
                    displayed = result["claims"]
                    if displayed:
                        result["answer"]="\n\n".join(p["text"]+" "+" ".join(
                            f'[{eid}]' for eid in dict.fromkeys(c["evidence_id"] for c in p["citations"])) for p in displayed)
                    claims = displayed
                    if payload["evidence_status"]!="ANSWERED" and claims:
                        result["status"]="partial"
                    result["model_declared_evidence_status"]=payload["evidence_status"]
                    result["scope_status"]="IN_SCOPE"
                    irrelevant_only=not claims and rejected and all(p["reasons"] in (["grounding_irrelevant"],["unverified_corpus_absence"]) for p in rejected)
                    if not claims:
                        if action == "more" and any(turn.get("answered_facts") for turn in history):
                            result["answer"] = "这次查到的就这些。"
                            result["missing_information"] = []
                        elif action in {"followup", "more"}:
                            result["answer"] = "这项暂时查不到。"
                        else:
                            result["answer"] = "这项要求请向学院确认。"
                    result["evidence_status"]=("VALIDATION_BLOCKED" if not claims and rejected and not irrelevant_only else
                        "INSUFFICIENT_EVIDENCE" if not claims else "PARTIAL" if result["status"]=="partial" else "ANSWERED")
        except (GenerationError,AnswerFormatError,ValueError,KeyError) as error:
            metadata=getattr(error,"generation",None)
            if metadata:responses.append(metadata)
            usage=provider_usage.get()
            if usage is not None:usage["generation_unknown"]=True
            kind=error.kind if isinstance(error,GenerationError) else "invalid_generated_output"
            if kind=="context_limit":attempts-=1
            result={**build_display_response(failure={"kind":kind, "stage":stage}),"scope_status":None,
                    "evidence_status":"GENERATION_FAILED","generation_state":"failed",
                    "failure_message":FAILURE_MESSAGES.get(kind,"这次没能生成回答，请稍后再试。")}
        blocked = result.get("evidence_status") == "VALIDATION_BLOCKED"
        if blocked and action == "more":
            result["answer"] = ("这次能确认的就这些。" if any(turn.get("answered_facts") for turn in history)
                                else "暂时没有可以确认的补充。")
        elif blocked and action == "followup":
            result["answer"] = "这项暂时没核对出来。"
        elif result.get("failure") or blocked:
            result["retrieved_references"] = retrieved_references(context)
            if blocked:
                result["answer"] = ("这次没能核对出答案。可以先看下方原文。" if result["retrieved_references"]
                                    else "这次没能核对出答案，请向学院确认。")
        def total(field):
            values=[getattr(r,field) for r in responses]
            return sum(values) if all(type(v) is int for v in values) else None
        result.update(answer_mode="narrative",model=self.client.model,provider=self.client.provider,
            schema_version=VERSION,prompt_version=PROMPT_VERSION,
            answer_origin="model_generated" if result.get("claims") else "program_boundary",usage={"input_tokens":total("input_tokens"),
                "output_tokens":total("output_tokens"),"generation_requests":attempts,
                "prompt_utf8_bytes":prompt_bytes(messages)},
            latency_ms={**hits.get("timing_ms",{}),"generation":sum(r.elapsed_ms or 0 for r in responses),
                        "end_to_end":(perf_counter()-start)*1000})
        if self.trace:
            result["trace_id"]=self.trace({"messages":messages,"messages_sha256":sha256(json.dumps(messages,ensure_ascii=False).encode()).hexdigest(),
                "review_schema_version": REVIEW_VERSION, "review_messages":review_data,"raw_response":raw,"raw_review":review_raw,
                "retrieval":{name:[h["chunk"]["chunk_id"] for h in hits.get(name) or []] for name in ("bm25","vector","reranked","context")},
                "result":result,"rejected_paragraphs":rejected,"facet_retrieval":hits.get("facet_retrieval")})
        return result
