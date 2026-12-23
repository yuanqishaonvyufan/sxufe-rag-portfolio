"""Quote-grounded semantic review; mechanical binding never decides policy meaning."""
import re
from .citation_validator import AnswerFormatError
from .model_contract import generation_schema, validate_contract
from .qa import parse_answer
from .qa_schema import object_schema, array_schema

VERSION = 'quoted-entailment-v1.5'


def quantity_anchor_failures(statement, quotes, sources):
    """A one-way literal preservation guard, never a semantic proof or a policy lookup."""
    normalize=lambda value:re.sub(r'\s+','',value)
    body=statement
    for source in sources:
        for field in ('policy_version','article_id','issue_date','source_file'):
            if value:=source.get(field):body=body.replace(value,'')
    numbers=set(re.findall(r'\d+(?:\.\d+)?',normalize(body)))
    candidates=[]
    for item in quotes:
        quote=item['quote']
        for match in re.finditer(r'\d+(?:\.\d+)?',quote):
            # Preserve line, list and clause boundaries before removing layout whitespace.
            prefix=normalize(re.split(r'[，,。；;：:\n\r.!?！？]',quote[:match.start()])[-1])
            if prefix:candidates.append((prefix,match.group()))
    # Only guard values actually used by the selected proof. Reference/version numbers elsewhere
    # in the statement are not measurements. Their truth remains the independent reviewer's task.
    quoted_numbers={number for _,number in candidates}
    return sorted(number for number in numbers & quoted_numbers if not any(number==value and prefix in normalize(statement)
                                                                          for prefix,value in candidates))


def contract(facts, quote_bank):
    # Provider output already has a token cap. Diagnostic prose length must not invalidate otherwise valid decisions.
    text = {'type': 'string', 'minLength': 0}
    verdict = {'type': 'string', 'enum': ['supported', 'unsupported', 'contradicted', 'condition_mismatch']}
    rows = {}
    for fact in facts:
        rows[fact['fact_id']] = object_schema(verdict=verdict, scope_preserved={'type': 'boolean'},
            is_quantity={'type':'boolean'},
            statement_scope=text, source_scope=text, reason=text,
            source_quotes={**array_schema({'type':'string','enum':[
                identifier for identifier,item in quote_bank.items()
                if item['evidence_id'] in {citation['evidence_id'] for citation in fact['citations']}
            ]}), 'maxItems':8})
    return object_schema(checks=object_schema(**rows))


def review_truth(packet, call, messages_for, records):
    from .coverage_scope import source_parts
    quote_bank={}
    for source in source_parts(packet['sources']):
        for part in source['parts']:
            quote_bank['Q'+str(len(quote_bank)+1)]={'evidence_id':source['evidence_id'],'quote':part}
    schema = contract(packet['facts'], quote_bank)
    messages = messages_for('system_prompt_entailment_evidence_v1.md', {**packet,'quote_bank':quote_bank})
    record = {'stage': 'entailment', 'messages': messages, 'response_schema': schema, 'contract': VERSION,'quote_bank':quote_bank}
    records.append(record)
    with generation_schema(schema):
        response = call(messages)
    record['raw_response'] = response.content
    payload = parse_answer(response.content)
    validate_contract(payload, schema)
    sources = {source['evidence_id']: source['text'] for source in packet['sources']}
    facts = {fact['fact_id']:fact for fact in packet['facts']}
    checks, invalid = [], []
    for identifier, decision in payload['checks'].items():
        quotes=[quote_bank[key] for key in decision['source_quotes']]
        verdict = decision['verdict']
        if verdict == 'supported' and not decision['scope_preserved']:
            verdict = 'condition_mismatch'
        if verdict == 'supported' and (not decision['source_quotes'] or any(
                not item['quote'].strip() or item['quote'] not in sources.get(item['evidence_id'], '')
                for item in quotes)):
            verdict = 'unsupported'
            invalid.append(identifier)
        if verdict == 'supported' and decision['is_quantity'] and quantity_anchor_failures(
                facts[identifier]['text'],quotes,packet['sources']):
            verdict='condition_mismatch'
        supported = verdict == 'supported'
        checks.append({'fact_id': identifier, 'entailed': supported, 'contradicted': verdict == 'contradicted',
            'conditions_preserved': supported, 'relevant': True, 'reason': verdict,
            'source_metric':decision['source_scope'],'statement_metric':decision['statement_scope'],
            'source_support':quotes})
    record['invalid_source_quotes'] = invalid
    return checks
