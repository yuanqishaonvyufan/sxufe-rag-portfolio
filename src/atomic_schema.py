"""Request-local facts and independent entailment/coverage contracts."""
from .qa_schema import STRING, array_schema, object_schema

VERSION = "qa-web-atomic-v1.1.0"
REVIEW_VERSION = "qa-web-atomic-review-v1.1.0"
BOOL = {"type": "boolean"}
MAX_REQUIREMENTS = 48
DIAGNOSTIC = {"type": "string", "minLength": 0}
SCOPE = {"type": "string", "enum": ["IN_SCOPE", "OUT_OF_SCOPE", "UNCERTAIN"]}
EVIDENCE = object_schema(evidence_id=STRING)
REQUIREMENT = object_schema(requirement_id=STRING, label=STRING)
FACT_V1 = object_schema(fact_id=STRING, text=STRING, requirement_ids=array_schema(STRING),
                     evidence=array_schema(EVIDENCE))
SCHEMA_V1 = object_schema(scope=SCOPE, requirements=array_schema(REQUIREMENT), facts=array_schema(FACT_V1))
# Text validity belongs to per-fact binding, so one empty item cannot discard valid siblings.
FACT = {**FACT_V1, 'properties': {**FACT_V1['properties'], 'text': DIAGNOSTIC}}
SCHEMA = object_schema(scope=SCOPE, requirements=array_schema(REQUIREMENT), facts=array_schema(FACT))
CHECK = object_schema(fact_id=STRING, entailed=BOOL, contradicted=BOOL,
                      conditions_preserved=BOOL, relevant=BOOL, reason=DIAGNOSTIC)
COVERAGE = object_schema(requirement_id=STRING, answered=BOOL, recoverable=BOOL, fact_ids=array_schema(STRING), reason=DIAGNOSTIC)
REVIEW_SCHEMA_V1 = object_schema(checks=array_schema(CHECK), coverage=array_schema(COVERAGE))
AUDIT_REQUIREMENT = object_schema(requirement_id=STRING, label=STRING, evidence_ids=array_schema(STRING))
REVIEW_SCHEMA = object_schema(requirements=array_schema(AUDIT_REQUIREMENT), checks=array_schema(CHECK), coverage=array_schema(COVERAGE))
PLAN_VERSION = 'qa-web-atomic-plan-v1.3.0'
PLAN_SCHEMA_V1 = object_schema(scope=SCOPE, requirements=array_schema(AUDIT_REQUIREMENT))
PLAN_SCHEMA_V11 = object_schema(scope=SCOPE,source_plans=array_schema(object_schema(
    evidence_id=STRING,requirements=array_schema(STRING))))
PLAN_SCHEMA_V12 = object_schema(scope=SCOPE,question_requirements=array_schema(STRING),
                           source_plans=PLAN_SCHEMA_V11['properties']['source_plans'])
PLAN_SCHEMA = PLAN_SCHEMA_V11
PLANNED_REVIEW_VERSION = 'qa-web-atomic-review-v1.7.0'
PLANNED_REVIEW_SCHEMA_V12 = REVIEW_SCHEMA_V1
QUESTION_GAP = object_schema(question_quote=STRING,recoverable=BOOL,evidence_ids=array_schema(STRING))
PLANNED_REVIEW_SCHEMA_V13 = object_schema(checks=array_schema(CHECK),coverage=array_schema(COVERAGE),question_gaps=array_schema(QUESTION_GAP))
APPLICABLE_COVERAGE=object_schema(requirement_id=STRING,applicable=BOOL,answered=BOOL,recoverable=BOOL,
                                 fact_ids=array_schema(STRING),reason=DIAGNOSTIC)
PLANNED_REVIEW_SCHEMA_V14=object_schema(checks=array_schema(CHECK),coverage=array_schema(APPLICABLE_COVERAGE),
                                   question_gaps=array_schema(QUESTION_GAP))
COMPACT_CHECK=object_schema(fact_id=STRING,
    verdict={'type':'string','enum':['supported','unsupported','contradicted','condition_mismatch']},relevant=BOOL)
COMPACT_COVERAGE=object_schema(requirement_id=STRING,
    status={'type':'string','enum':['complete','needs_supplement','unavailable','not_applicable']},
    fact_ids=array_schema(STRING))
PLANNED_REVIEW_SCHEMA_V15=object_schema(checks=array_schema(COMPACT_CHECK),coverage=array_schema(COMPACT_COVERAGE),
                                   question_gaps=array_schema(QUESTION_GAP))
EXPLAINED_COVERAGE=object_schema(requirement_id=STRING,
    status=COMPACT_COVERAGE['properties']['status'],fact_ids=array_schema(STRING),
    reason={'type':'string','minLength':1,'maxLength':80})
PLANNED_REVIEW_SCHEMA_V16=object_schema(checks=array_schema(COMPACT_CHECK),coverage=array_schema(EXPLAINED_COVERAGE),
                                   question_gaps=array_schema(QUESTION_GAP))
PART_COVERAGE={**EXPLAINED_COVERAGE,'properties':{**EXPLAINED_COVERAGE['properties'],
    'part_statuses':array_schema({'type':'integer','enum':[0,1,2,3]})},
    'required':[*EXPLAINED_COVERAGE['required'],'part_statuses']}
PLANNED_REVIEW_SCHEMA=object_schema(checks=array_schema(COMPACT_CHECK),coverage=array_schema(PART_COVERAGE),
                                   question_gaps=array_schema(QUESTION_GAP))
INVENTORY_VERSION='qa-source-inventory-v1.0.0'
INVENTORY_SCHEMA=object_schema(source_plans=array_schema(object_schema(evidence_id=STRING,propositions=array_schema(STRING))))
SOURCE_COVERAGE_VERSION = 'qa-web-source-coverage-v1.0.0'
SOURCE_COVERAGE_SCHEMA = object_schema(scope=SCOPE, item_checks=array_schema(object_schema(
    item_id=STRING, include=BOOL, label=DIAGNOSTIC)))
