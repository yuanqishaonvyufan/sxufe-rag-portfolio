"""Request-local structural bounds; never decide whether a policy statement is true."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy

from .atomic_schema import PLANNED_REVIEW_SCHEMA, MAX_REQUIREMENTS
from .citation_validator import AnswerFormatError, validate_shape

active_schema = ContextVar('structured_generation_schema', default=None)
VERSION = 'bounded-review-v1.0'


@contextmanager
def generation_schema(schema):
    token = active_schema.set(schema)
    try:
        yield
    finally:
        active_schema.reset(token)


def rows_schema(template, rows, identifier):
    items = []
    for row in rows:
        item = deepcopy(template)
        item['properties'][identifier] = {'type': 'string', 'const': row[identifier]}
        items.append(item)
    result = {'type': 'array', 'items': template, 'minItems': len(rows), 'maxItems': len(rows)}
    if items:
        result['prefixItems'] = items
    return result


def review_schema(stage, packet):
    schema = deepcopy(PLANNED_REVIEW_SCHEMA)
    properties = schema['properties']
    facts = packet['facts']
    if stage == 'entailment':
        properties['checks'] = rows_schema(properties['checks']['items'], facts, 'fact_id')
        properties['coverage']['maxItems'] = 0
        properties['question_gaps']['maxItems'] = 0
        return schema
    requirements = packet['requirements']
    properties['checks']['maxItems'] = 0
    properties['coverage'] = rows_schema(properties['coverage']['items'], requirements, 'requirement_id')
    targets = {row['requirement_id']: row for row in packet.get('coverage_targets') or []}
    for item, requirement in zip(properties['coverage'].get('prefixItems', []), requirements):
        item['properties']['part_statuses']['maxItems'] = len(targets.get(requirement['requirement_id'], {}).get('parts', []))
        item['properties']['fact_ids']['maxItems'] = len(facts)
    properties['question_gaps']['maxItems'] = min(MAX_REQUIREMENTS, max(4, len(requirements)))
    gap = properties['question_gaps']['items']['properties']
    gap['question_quote']['maxLength'] = 160
    gap['evidence_ids']['maxItems'] = len(packet['sources'])
    return schema


def validate_contract(value, schema):
    """Enforce new bounds locally without reinterpreting historical protocols."""
    validate_shape(value, schema)
    def bounds(item, definition):
        if 'const' in definition and item != definition['const']:
            raise AnswerFormatError('Response identity does not match the request')
        if 'enum' in definition and item not in definition['enum']:
            raise AnswerFormatError('Response enum outside the contract')
        if isinstance(item, (str, list)):
            low, high = ('minLength', 'maxLength') if isinstance(item, str) else ('minItems', 'maxItems')
            if len(item) < definition.get(low, 0) or high in definition and len(item) > definition[high]:
                raise AnswerFormatError('Response exceeds its structural bounds')
        if isinstance(item, dict):
            for key, child in item.items():
                bounds(child, definition['properties'][key])
        if isinstance(item, list):
            prefix = definition.get('prefixItems', [])
            for index, child in enumerate(item):
                bounds(child, prefix[index] if index < len(prefix) else definition['items'])
    bounds(value, schema)
