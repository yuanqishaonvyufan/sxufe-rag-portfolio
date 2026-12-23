"""Versioned fact graph response schemas and exact anchor selectors."""

from .qa_schema_v2 import OUTPUT_SCHEMA as V2_OUTPUT_SCHEMA, SCHEMA_VERSION as V2_SCHEMA_VERSION

V3_SCHEMA_VERSION = "qa-v3.0.0"
SCHEMA_VERSION = "qa-v4.0.0"
COMPACT_SCHEMA_VERSION = "qa-v4.1.0"
EXACT_ANCHOR_SCHEMAS = (SCHEMA_VERSION, COMPACT_SCHEMA_VERSION)
SOURCE_SCHEMA_VERSION = "qa-source-v1.0.0"
EVIDENCE_SCHEMA_VERSION = "qa-evidence-v1.0.0"
LEGACY_SCHEMA_VERSION = "qa-v1.0.0"
ASPECT_STATES = ("supported", "missing", "conflict")
STRING = {"type": "string"}


def object_schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def array_schema(items):
    return {"type": "array", "items": items}


ANCHOR = object_schema(evidence_id=STRING, anchor=STRING)
FACT = object_schema(fact_id=STRING, text=STRING, evidence=array_schema(ANCHOR))
ASPECT = object_schema(aspect_id=STRING, aspect=STRING, status={"type": "string", "enum": list(ASPECT_STATES)},
                       fact_ids=array_schema(STRING))
V3_OUTPUT_SCHEMA = object_schema(coverage_items=array_schema(ASPECT), facts=array_schema(FACT),
                                 missing_information=array_schema(STRING), warnings=array_schema(STRING))
SELECTOR = object_schema(evidence_id=STRING, anchor_text=STRING, anchor_occurrence={"type": "integer"}, fact_id=STRING,
                         evidence_kind={"type": "string", "enum": ["text", "structured_table_row"]})
OUTPUT_SCHEMA = object_schema(coverage_items=array_schema(ASPECT),
                              facts=array_schema(object_schema(fact_id=STRING, text=STRING, evidence=array_schema(SELECTOR))),
                              missing_information=array_schema(STRING), warnings=array_schema(STRING))

COMPACT_SELECTOR = object_schema(evidence_id=STRING, anchor_text=STRING, evidence_kind=SELECTOR["properties"]["evidence_kind"])
COMPACT_OUTPUT_SCHEMA = object_schema(
    coverage_items=array_schema(ASPECT),
    facts=array_schema(object_schema(fact_id=STRING, text=STRING, evidence=array_schema(COMPACT_SELECTOR))),
)


SOURCE_OUTPUT_SCHEMA = object_schema(selections=array_schema(COMPACT_SELECTOR), unanswered_aspect_ids=array_schema(STRING))


EVIDENCE_OUTPUT_SCHEMA = object_schema(evidence_ids=array_schema(STRING), unanswered_aspect_ids=array_schema(STRING))


def schema_for(version):
    if version=='qa-source-inventory-v1.0.0':
        from .atomic_schema import INVENTORY_SCHEMA
        return INVENTORY_SCHEMA
    if version in {'qa-web-atomic-review-v1.2.0','qa-web-atomic-review-v1.3.0','qa-web-atomic-review-v1.4.0','qa-web-atomic-review-v1.5.0','qa-web-atomic-review-v1.6.0','qa-web-atomic-review-v1.7.0'}:
        from .atomic_schema import PLANNED_REVIEW_SCHEMA,PLANNED_REVIEW_SCHEMA_V12,PLANNED_REVIEW_SCHEMA_V13,PLANNED_REVIEW_SCHEMA_V14,PLANNED_REVIEW_SCHEMA_V15,PLANNED_REVIEW_SCHEMA_V16
        return {'qa-web-atomic-review-v1.2.0':PLANNED_REVIEW_SCHEMA_V12,
                'qa-web-atomic-review-v1.3.0':PLANNED_REVIEW_SCHEMA_V13,
                'qa-web-atomic-review-v1.4.0':PLANNED_REVIEW_SCHEMA_V14,
                'qa-web-atomic-review-v1.5.0':PLANNED_REVIEW_SCHEMA_V15,
                'qa-web-atomic-review-v1.6.0':PLANNED_REVIEW_SCHEMA_V16,
                'qa-web-atomic-review-v1.7.0':PLANNED_REVIEW_SCHEMA}[version]
    if version == 'qa-web-source-coverage-v1.0.0':
        from .atomic_schema import SOURCE_COVERAGE_SCHEMA
        return SOURCE_COVERAGE_SCHEMA
    if version in {'qa-web-atomic-plan-v1.0.0','qa-web-atomic-plan-v1.1.0','qa-web-atomic-plan-v1.2.0','qa-web-atomic-plan-v1.3.0'}:
        from .atomic_schema import PLAN_SCHEMA,PLAN_SCHEMA_V1,PLAN_SCHEMA_V11,PLAN_SCHEMA_V12
        return {'qa-web-atomic-plan-v1.0.0':PLAN_SCHEMA_V1,'qa-web-atomic-plan-v1.1.0':PLAN_SCHEMA_V11,
                'qa-web-atomic-plan-v1.2.0':PLAN_SCHEMA_V12,'qa-web-atomic-plan-v1.3.0':PLAN_SCHEMA}[version]
    if version in {"qa-web-atomic-v1.0.0", "qa-web-atomic-v1.1.0", "qa-web-atomic-review-v1.0.0", "qa-web-atomic-review-v1.1.0"}:
        from .atomic_schema import VERSION, SCHEMA, SCHEMA_V1, REVIEW_SCHEMA, REVIEW_SCHEMA_V1
        if version == 'qa-web-atomic-v1.0.0':return SCHEMA_V1
        if version == 'qa-web-atomic-review-v1.0.0':return REVIEW_SCHEMA_V1
        return SCHEMA if version == VERSION else REVIEW_SCHEMA
    if version in {"qa-web-generated-v1.0.0", "qa-web-grounding-v1.0.0", "qa-web-grounding-v1.1.0"}:
        from .generated_web_qa import SCHEMA, LEGACY_REVIEW_SCHEMA, REVIEW_SCHEMA
        return {"qa-web-generated-v1.0.0": SCHEMA, "qa-web-grounding-v1.0.0": LEGACY_REVIEW_SCHEMA,
                "qa-web-grounding-v1.1.0": REVIEW_SCHEMA}[version]
    from .narrative_schema import VERSION as NARRATIVE_VERSION, SCHEMA as NARRATIVE_SCHEMA, SCOPED_VERSION, SCOPED_SCHEMA
    if version == "qa-conversation-v1.0.0":
        from .web_conversation import SCHEMA
        return SCHEMA
    if version == SCOPED_VERSION:
        return SCOPED_SCHEMA
    if version == NARRATIVE_VERSION:
        return NARRATIVE_SCHEMA
    if version == EVIDENCE_SCHEMA_VERSION:
        return EVIDENCE_OUTPUT_SCHEMA
    if version == SOURCE_SCHEMA_VERSION:
        return SOURCE_OUTPUT_SCHEMA
    if version == COMPACT_SCHEMA_VERSION:
        return COMPACT_OUTPUT_SCHEMA
    if version == SCHEMA_VERSION:
        return OUTPUT_SCHEMA
    if version == V3_SCHEMA_VERSION:
        return V3_OUTPUT_SCHEMA
    if version == V2_SCHEMA_VERSION:
        return V2_OUTPUT_SCHEMA
    raise ValueError("Unknown structured answer schema")
