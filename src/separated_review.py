"""Keep entailment independent of the user's scope and coverage assessment."""
from .atomic_schema import PLANNED_REVIEW_SCHEMA
from .atomic_review import decode_review
from .citation_validator import AnswerFormatError, validate_shape
from .llm_client import GenerationError
from .qa import parse_answer
from .model_contract import generation_schema, review_schema, validate_contract


def review_separately(packet, call, messages_for, records):
    def request(stage, prompt, data):
        messages=messages_for(prompt,data)
        record={'stage':stage,'messages':messages}
        records.append(record)
        schema = review_schema(stage, data)
        record['response_schema'] = schema
        with generation_schema(schema):
            response=call(messages)
        record['raw_response']=response.content
        payload=parse_answer(response.content)
        validate_shape(payload,PLANNED_REVIEW_SCHEMA)
        validate_contract(payload,schema)
        return payload

    truth_packet = {'facts': packet['facts'], 'sources': packet['sources']}
    if packet.get('quoted_truth'):
        from .faithful_entailment import review_truth
        checks = review_truth(truth_packet, call, messages_for, records)
    else:
        truth=request('entailment','system_prompt_atomic_entailment_v1.md',truth_packet)
        if truth['coverage'] or truth['question_gaps']:
            raise AnswerFormatError('Entailment cannot decide coverage')
        checks=decode_review(truth)['checks']
    for check in checks:
        check['relevant']=True
    identifiers=[row['fact_id'] for row in checks]
    supported={row['fact_id'] for row in checks if identifiers.count(row['fact_id'])==1
               and row['entailed'] and not row['contradicted'] and row['conditions_preserved']}
    coverage_packet={**packet,'facts':[fact for fact in packet['facts'] if fact['fact_id'] in supported]}
    if packet.get('fixed_scope'):
        # Generator labels are not the frozen source inventory. Do not bias matching with its labels.
        coverage_packet['facts']=[{key:value for key,value in fact.items() if key!='requirement_ids'}
                                  for fact in coverage_packet['facts']]
        from .coverage_scope import fixed_coverage
        return fixed_coverage(coverage_packet, call, messages_for, records, checks)
    try:
        coverage=request('coverage','system_prompt_atomic_coverage_v1.md',coverage_packet)
        if coverage['checks']:
            raise AnswerFormatError('Coverage cannot override independent truth decisions')
        targets={row['requirement_id']:row for row in packet.get('coverage_targets') or []}
        invalid_items=[]
        for row in coverage['coverage']:
            target=targets.get(row['requirement_id'])
            if not target:continue
            parts=row['part_statuses']
            if row['status']=='not_applicable' and not parts:
                continue
            if len(parts)!=len(target.get('parts',[])):
                invalid_items.append(row['requirement_id'])
                row.update(status='unavailable',fact_ids=[],reason='该覆盖项的分句检查不完整，完整性待确认。')
                continue
            row['status']=('needs_supplement' if 0 in parts else 'unavailable' if 3 in parts else
                           'complete' if 1 in parts else 'not_applicable')
        review=decode_review(coverage)
        return {**review,'checks':checks,'coverage_validation_failures':invalid_items},None
    except (GenerationError,AnswerFormatError,ValueError,KeyError) as error:
        kind=error.kind if isinstance(error,GenerationError) else 'invalid_coverage_output'
        records[-1]['failure']=kind
        # Truth is already verified. Keep it and report the incomplete audit.
        missing=[{'requirement_id':row['requirement_id'],'applicable':True,'answered':False,
                  'recoverable':False,'fact_ids':[],'reason':'完整性核验未完成。'}
                 for row in packet['requirements']]
        return {'checks':checks,'coverage':missing,'question_gaps':[]},error
