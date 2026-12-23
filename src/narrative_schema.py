"""Web-only natural-language protocol. Historical Task05 schemas stay selectable."""

VERSION = "qa-narrative-v1.0.0"
SCOPED_VERSION = "qa-narrative-v2.1.0"
SCHEMA = {
    "type": "object",
    "properties": {
        "statements": {"type": "array", "items": {
            "type": "object", "properties": {
                "text": {"type": "string"},
                "evidence_ids": {"type": "array", "items": {"type": "string"}},
            }, "required": ["text", "evidence_ids"], "additionalProperties": False,
        }},
        "unanswered_aspect_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["statements", "unanswered_aspect_ids"],
    "additionalProperties": False,
}

SCOPED_SCHEMA = {
    **SCHEMA,
    "properties": {
        "scope": {"type": "string", "enum": ["IN_SCOPE", "OUT_OF_SCOPE", "UNCERTAIN"]},
        "evidence_status": {"type": "string", "enum": ["ANSWERED", "PARTIAL", "INSUFFICIENT_EVIDENCE"]},
        "selected_option_ids": {"type": "array", "description": "Choose relevant verified phrase IDs first. Do not repeat them as prose.", "items": {"type": "string"}},
        **SCHEMA["properties"],
        "cite_previous_answer": {"type": "boolean"},
    },
    "required": ["scope", "evidence_status", "selected_option_ids", *SCHEMA["required"], "cite_previous_answer"],
}
