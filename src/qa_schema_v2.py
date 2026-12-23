"""Wire schema for the anchor-based answer protocol."""

SCHEMA_VERSION = "qa-v2.0.0"
LEGACY_SCHEMA_VERSION = "qa-v1.0.0"
ASPECT_STATES = ("supported", "missing", "conflict")
STRING = {"type": "string"}


def object_schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def array_schema(items):
    return {"type": "array", "items": items}


ANCHOR = object_schema(evidence_id=STRING, anchor=STRING)
FACT = object_schema(aspect_id=STRING, text=STRING, evidence=array_schema(ANCHOR))
ASPECT = object_schema(aspect_id=STRING, aspect=STRING, status={"type": "string", "enum": list(ASPECT_STATES)},
                       evidence_ids=array_schema(STRING))
OUTPUT_SCHEMA = object_schema(coverage_items=array_schema(ASPECT), facts=array_schema(FACT),
                              missing_information=array_schema(STRING), warnings=array_schema(STRING))
