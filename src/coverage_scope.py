"""Freeze relevance before seeing an answer; review coverage without moving that scope."""
import json
import re
from copy import deepcopy
from hashlib import sha256

from .atomic_schema import SCOPE, QUESTION_GAP
from .citation_validator import AnswerFormatError
from .llm_client import GenerationError
from .model_contract import generation_schema, rows_schema, validate_contract
from .qa import parse_answer
from .qa_schema import STRING, array_schema, object_schema

VERSION = 'scope-first-review-v3.1'


def support_inside_scope(check, targets):
    """Locate already selected proof within the frozen source spans; do not decide semantics."""
    compact=lambda text:re.sub(r'\s+','',text)
    for support in check.get('source_support',[]):
        quote=compact(support['quote'])
        if not quote:continue
        for target in targets:
            if target['evidence_id']!=support['evidence_id']:continue
            if any((part:=compact(text)) and (part in quote or quote in part) for text in target['parts']):
                return True
    return False
MAX_SCOPE_PARTS = 240


def source_parts(sources):
    rows = []
    for source in sources:
        text = source['text']
        spans = []
        for match in re.finditer(r'[^，,。；;\n]+[，,。；;]?', text):
            raw = match.group()
            start = match.start() + len(raw) - len(raw.lstrip())
            end = match.end() - len(raw) + len(raw.rstrip())
            if start < end:
                spans.append((start, end))
        rows.append({'evidence_id': source['evidence_id'], 'text': text, 'spans': spans})
    group = 1
    while sum((len(row['spans']) + group - 1) // group for row in rows) > MAX_SCOPE_PARTS:
        group += 1
    return [{'evidence_id': row['evidence_id'], 'parts': [
        row['text'][spans[0][0]:spans[-1][1]] for offset in range(0, len(row['spans']), group)
        if (spans := row['spans'][offset:offset + group])]} for row in rows]


def named_parts(parts):
    return {'P' + str(index): text for index, text in enumerate(parts, 1)}


def scope_schema(parts):
    role = {'type': 'string', 'enum': ['answer', 'condition', 'context', 'structure', 'unrelated']}
    rows = {}
    for row in parts:
        identifiers = list(named_parts(row['parts']))
        boundary = {'type': 'string', 'minLength': 0, 'enum': [''] + identifiers}
        rows[row['evidence_id']] = object_schema(
            unit_role={'type': 'string', 'enum': ['primary', 'support', 'unrelated']},
            start_part=boundary, end_part=boundary,
            parts=object_schema(**{identifier: role for identifier in identifiers}))
    return object_schema(scope=SCOPE,
        answer_mode={'type': 'string', 'enum': ['overview', 'focused']},
        source_checks=object_schema(**rows))


def freeze_scope(question, sources, call, messages_for, record):
    parts = source_parts(sources)
    packet = {'question': question, 'sources': sources, 'source_parts': [
        {**row, 'parts': named_parts(row['parts'])} for row in parts]}
    schema = scope_schema(parts)
    messages = messages_for('system_prompt_source_scope_v3.md', packet)
    record.update(messages=messages, response_schema=schema)
    with generation_schema(schema):
        response = call(messages)
    record['raw_response'] = response.content
    payload = parse_answer(response.content)
    validate_contract(payload, schema)
    by_id = {source['evidence_id']: source for source in sources}
    requirements, guides, generation_ids = [], [], []
    for source in parts:
        decision = payload['source_checks'][source['evidence_id']]
        decisions = decision['parts']
        indexed = named_parts(source['parts'])
        if decision['unit_role'] == 'unrelated':
            continue
        if payload['answer_mode'] == 'overview' and decision['unit_role'] == 'primary':
            identifiers = list(indexed)
            if decision['start_part'] not in indexed or decision['end_part'] not in indexed:
                raise AnswerFormatError('A primary source needs its original unit boundaries')
            first, last = identifiers.index(decision['start_part']), identifiers.index(decision['end_part'])
            if first > last: raise AnswerFormatError('Source unit boundaries are reversed')
            selected = [indexed[identifier] for identifier in identifiers[first:last+1]
                        if decisions[identifier] != 'structure']
        else:
            selected = [part for identifier, part in indexed.items() if decisions[identifier] == 'answer']
        if selected or any(role == 'condition' for role in decisions.values()):
            generation_ids.append(source['evidence_id'])
        if not selected:
            continue
        original = by_id[source['evidence_id']]
        requirement = {'requirement_id': 'S' + str(len(requirements) + 1),
                       'label': (original.get('section') or original.get('article_id') or '相关原文')[:100] + '中的相关要求'}
        requirements.append(requirement)
        guides.append({**requirement, 'evidence_id': source['evidence_id'], 'source_hint': '\n'.join(selected),
                       'parts': selected, 'fixed_relevance': True, 'unverified_navigation_only': True})
    digest = sha256(json.dumps({'packet': packet, 'decision': payload, 'guides': guides}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    record.update(requirements=deepcopy(requirements), coverage_targets=deepcopy(guides), scope_sha256=digest,
                  scope=payload['scope'], answer_mode=payload['answer_mode'], generation_evidence_ids=generation_ids)
    return requirements, guides


def fixed_coverage_schema(packet):
    facts, sources = packet['facts'], packet['sources']
    fact_ids = {'type': 'string', **({'enum': [fact['fact_id'] for fact in facts]} if facts else {})}
    evidence_ids = {'type': 'string', **({'enum': [source['evidence_id'] for source in sources]} if sources else {})}
    part = object_schema(status={'type': 'integer', 'enum': [0, 1, 3]},
        fact_ids={**array_schema(fact_ids), 'maxItems': len(facts)},
        evidence_ids={**array_schema(evidence_ids), 'maxItems': len(sources)})
    gap = deepcopy(QUESTION_GAP)
    gap['properties']['question_quote'].update(minLength=4, maxLength=160)
    gap['properties']['evidence_ids'] = {**array_schema(evidence_ids), 'maxItems': len(sources)}
    targets = {target['requirement_id']: target for target in packet.get('coverage_targets') or []}
    rows = {}
    for requirement in packet['requirements']:
        parts = targets.get(requirement['requirement_id'], {}).get('parts', [requirement['label']])
        rows[requirement['requirement_id']] = object_schema(part_checks=object_schema(**{
            identifier: part for identifier in named_parts(parts)}))
    return object_schema(coverage=object_schema(**rows),
        question_gaps={**array_schema(gap), 'maxItems': max(4, len(packet['requirements']))})


def fixed_coverage(packet, call, messages_for, records, checks):
    schema = fixed_coverage_schema(packet)
    record = {'stage': 'coverage', 'response_schema': schema}
    records.append(record)
    try:
        wire_packet = {**packet, 'coverage_targets': [{**target, 'parts': named_parts(target['parts'])}
            for target in packet.get('coverage_targets') or []]}
        messages = messages_for('system_prompt_fixed_coverage_v2.md', wire_packet)
        record['messages'] = messages
        with generation_schema(schema):
            response = call(messages)
        record['raw_response'] = response.content
        payload = parse_answer(response.content)
        validate_contract(payload, schema)
        targets = {row['requirement_id']: row for row in packet.get('coverage_targets') or []}
        facts = {fact['fact_id']: fact for fact in packet['facts']}
        coverage, failures = [], []
        for requirement in packet['requirements']:
            identifier = requirement['requirement_id']
            row = payload['coverage'][identifier]
            target = targets.get(identifier, {})
            codes, used, evidence = [], set(), set()
            for part_id in named_parts(target.get('parts', [requirement['label']])):
                part = row['part_checks'][part_id]
                code = part['status']
                identifiers = part['fact_ids']
                if code == 1 and (not identifiers or any(target.get('evidence_id') and
                        target['evidence_id'] not in {citation['evidence_id'] for citation in facts[fid]['citations']}
                        for fid in identifiers)):
                    code = 3
                    failures.append(identifier)
                codes.append(code)
                used.update(identifiers)
                evidence.update(part['evidence_ids'])
            coverage.append({'requirement_id': identifier, 'applicable': True,
                'answered': bool(codes) and all(code == 1 for code in codes), 'recoverable': 0 in codes,
                'fact_ids': sorted(used), 'evidence_ids': sorted(evidence), 'part_statuses': codes, 'reason': '逐分句核对：缺项见原文检查结果。'})
        return {'checks': checks, 'coverage': coverage, 'question_gaps': payload['question_gaps'],
                'coverage_validation_failures': sorted(set(failures))}, None
    except (GenerationError, AnswerFormatError, ValueError, KeyError) as error:
        record['failure'] = error.kind if isinstance(error, GenerationError) else 'invalid_fixed_coverage'
        missing = [{'requirement_id': row['requirement_id'], 'applicable': True, 'answered': False,
                    'recoverable': False, 'fact_ids': [], 'reason': '完整性核验未完成。'} for row in packet['requirements']]
        return {'checks': checks, 'coverage': missing, 'question_gaps': []}, error
