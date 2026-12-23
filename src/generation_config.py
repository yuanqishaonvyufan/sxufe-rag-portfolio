"""Generation profiles independent of retrieval and QA validation."""

from dataclasses import dataclass, replace

from .qa_schema import COMPACT_SCHEMA_VERSION, EVIDENCE_SCHEMA_VERSION, LEGACY_SCHEMA_VERSION, SCHEMA_VERSION, SOURCE_SCHEMA_VERSION, V3_SCHEMA_VERSION

BEIJING_BASE = "https://dashscope.aliyuncs.com/api/v1"
GENERATION_PATH = "/services/aigc/text-generation/generation"
MULTIMODAL_PATH = "/services/aigc/multimodal-generation/generation"


@dataclass(frozen=True)
class GenerationProfile:
    provider: str
    model: str
    path: str
    schema_version: str
    response_format: str
    multimodal: bool = False
    base_address: str = BEIJING_BASE
    timeout: int = 60
    max_input_tokens: int = 29_696
    max_output_tokens: int = 3_072
    context_window: int = 32_768
    thinking_budget: int = 0


QWEN_MAX = GenerationProfile("dashscope", "qwen-max", GENERATION_PATH, LEGACY_SCHEMA_VERSION, "json_object")
QWEN38_FLASH = GenerationProfile("dashscope", "qwen3.8-flash", MULTIMODAL_PATH, SCHEMA_VERSION, "json_schema",
                                 multimodal=True)
# Retain the historical profile for v4 reproduction.
COMPACT_FLASH_PROFILE = replace(QWEN38_FLASH, schema_version=COMPACT_SCHEMA_VERSION,
                                max_output_tokens=6144, context_window=40_960)
SOURCE_FLASH_PROFILE = replace(COMPACT_FLASH_PROFILE, schema_version=SOURCE_SCHEMA_VERSION)
EVIDENCE_FLASH_PROFILE = replace(SOURCE_FLASH_PROFILE, schema_version=EVIDENCE_SCHEMA_VERSION)
from .narrative_schema import SCOPED_VERSION, VERSION as NARRATIVE_VERSION
NARRATIVE_FLASH_PROFILE = replace(EVIDENCE_FLASH_PROFILE, schema_version=NARRATIVE_VERSION)
SCOPED_FLASH_PROFILE = replace(NARRATIVE_FLASH_PROFILE, schema_version=SCOPED_VERSION)
CONVERSATION_FLASH_PROFILE = replace(SCOPED_FLASH_PROFILE, schema_version="qa-conversation-v1.0.0",
                                     timeout=20, max_input_tokens=10000, max_output_tokens=512)
WEB_GENERATED_PROFILE = replace(SCOPED_FLASH_PROFILE, schema_version="qa-web-generated-v1.0.0")
WEB_REVIEW_V1_PROFILE = replace(SCOPED_FLASH_PROFILE, schema_version="qa-web-grounding-v1.0.0",
                                max_input_tokens=29696, max_output_tokens=4096, timeout=60)
WEB_REVIEW_PROFILE = replace(WEB_REVIEW_V1_PROFILE, schema_version="qa-web-grounding-v1.1.0")
ATOMIC_PROFILE = replace(WEB_GENERATED_PROFILE, schema_version="qa-web-atomic-v1.1.0",
                         max_input_tokens=60000, max_output_tokens=8192, context_window=73728)
ATOMIC_REVIEW_PROFILE = replace(WEB_REVIEW_PROFILE, schema_version="qa-web-atomic-review-v1.1.0",
                                max_input_tokens=60000, max_output_tokens=8192, context_window=73728)
DEFAULT_PROFILE = EVIDENCE_FLASH_PROFILE
ATOMIC_PLAN_PROFILE = replace(ATOMIC_PROFILE,schema_version='qa-web-atomic-plan-v1.3.0',max_output_tokens=4096)
INVENTORY_PROFILE=replace(ATOMIC_PROFILE,schema_version='qa-source-inventory-v1.0.0')
HISTORICAL_H_PROFILE = replace(QWEN38_FLASH, schema_version=V3_SCHEMA_VERSION)
PROFILES = {(profile.provider, profile.model): profile for profile in (QWEN_MAX, QWEN38_FLASH)}
PROFILES[("dashscope", "qwen3.7-plus")] = replace(ATOMIC_REVIEW_PROFILE, model="qwen3.7-plus")
