"""Single synchronous generation with sanitized errors and provider usage."""

from dataclasses import dataclass, replace
from math import isfinite
from time import perf_counter

from .dashscope_http import SinglePost, quiet_sdk
from .generation_config import BEIJING_BASE, GENERATION_PATH, COMPACT_FLASH_PROFILE, SOURCE_FLASH_PROFILE, EVIDENCE_FLASH_PROFILE, DEFAULT_PROFILE, PROFILES, QWEN_MAX
from .qa_schema import schema_for, SCHEMA_VERSION, LEGACY_SCHEMA_VERSION

MODEL = DEFAULT_PROFILE.model
MAX_INPUT_TOKENS = 30_720
MAX_CONTEXT_TOKENS = 32_768
MAX_OUTPUT_TOKENS = 8192
DEFAULT_OUTPUT_TOKENS = 3072
DEFAULT_INPUT_TOKENS = MAX_CONTEXT_TOKENS - DEFAULT_OUTPUT_TOKENS
MESSAGE_OVERHEAD_RESERVE = 256


@dataclass(frozen=True)
class Generation:
    content: str
    input_tokens: int | None
    output_tokens: int | None
    elapsed_ms: float | None = None


class GenerationError(RuntimeError):
    def __init__(self, kind, *, generation=None, elapsed_ms=None):
        super().__init__(f"Generation failed ({kind})")
        self.kind = kind
        self.generation = generation
        self.elapsed_ms = elapsed_ms


def prompt_bytes(messages):
    return sum(len(msg["content"].encode("utf-8")) for msg in messages)


class LLMClient:
    def __init__(self, transport, *, model=MODEL, provider=DEFAULT_PROFILE.provider, timeout=60, max_input_tokens=DEFAULT_INPUT_TOKENS,
                 max_output_tokens=DEFAULT_OUTPUT_TOKENS, context_window=MAX_CONTEXT_TOKENS, token_counter=None, schema_version=None):
        if (not model.strip() or not isfinite(timeout) or timeout <= 0 or min(max_input_tokens, max_output_tokens) < 1
                or max_input_tokens + max_output_tokens > context_window):
            raise ValueError("Invalid generation configuration")
        if (provider, model) == (QWEN_MAX.provider, QWEN_MAX.model) and (max_input_tokens > MAX_INPUT_TOKENS or max_output_tokens > MAX_OUTPUT_TOKENS
                               or context_window > MAX_CONTEXT_TOKENS):
            raise ValueError("Configuration exceeds the published qwen-max limits")
        self.transport, self.model, self.timeout = transport, model, timeout
        self.provider = provider
        self.schema_version = schema_version or (LEGACY_SCHEMA_VERSION if model == QWEN_MAX.model else SCHEMA_VERSION)
        if self.schema_version != LEGACY_SCHEMA_VERSION:
            schema_for(self.schema_version)
        self.max_input_tokens, self.max_output_tokens = max_input_tokens, max_output_tokens
        self.context_window, self.token_counter = context_window, token_counter

    def generate(self, messages):
        if self.token_counter is None:
            input_budget = prompt_bytes(messages) + MESSAGE_OVERHEAD_RESERVE
        else:
            input_budget = self.token_counter(messages)
            if type(input_budget) is not int or input_budget < 1:
                raise GenerationError("token_count_invalid")
        if input_budget > self.max_input_tokens:
            raise GenerationError("context_limit")
        started = perf_counter()
        try:
            response = self.transport(messages, model=self.model, timeout=self.timeout, max_tokens=self.max_output_tokens)
        except GenerationError as error:
            raise GenerationError(error.kind, generation=error.generation, elapsed_ms=(perf_counter() - started) * 1000) from None
        except Exception as error:
            timed_out = isinstance(error, TimeoutError) or type(error).__name__ in {"Timeout", "ReadTimeout", "ConnectTimeout"}
            raise GenerationError("timeout" if timed_out else "transport_error", elapsed_ms=(perf_counter() - started) * 1000) from None
        elapsed = (perf_counter() - started) * 1000
        if not isinstance(response, Generation):
            raise GenerationError("provider_response_invalid", elapsed_ms=elapsed)
        if response.input_tokens is not None and response.output_tokens is not None and (
            response.input_tokens > self.max_input_tokens
            or response.output_tokens > self.max_output_tokens
            or response.input_tokens + response.output_tokens > self.context_window
        ):
            raise GenerationError("reported_context_limit", generation=response, elapsed_ms=elapsed)
        return replace(response, elapsed_ms=elapsed)


class DashScopeGenerationTransport:
    """Use the installed DashScope SDK and an explicitly authorized endpoint."""

    def __init__(self, sdk_call, api_key, *, profile=DEFAULT_PROFILE, approved=False, on_attempt=None):
        self.sdk_call, self._api_key, self.approved, self.on_attempt = sdk_call, api_key, approved, on_attempt
        self.profile = profile

    def __call__(self, messages, *, model, timeout, max_tokens):
        if self.approved is not True:
            raise GenerationError("authorization_required")
        if not self._api_key.strip():
            raise GenerationError("credential_missing")
        if model != self.profile.model:
            raise GenerationError("profile_model_mismatch")
        from requests import Session

        profile = self.profile
        options = {}
        if profile.multimodal:
            messages = [{"role": msg["role"], "content": [{"text": msg["content"]}]} for msg in messages]
            options["enable_thinking"] = profile.thinking_budget > 0
            if profile.thinking_budget:
                options['thinking_budget'] = profile.thinking_budget
        with Session() as session, quiet_sdk():
            session.trust_env = False
            response = self.sdk_call(
                model=model, api_key=self._api_key, messages=messages, request_timeout=timeout, max_tokens=max_tokens,
                result_format="message", response_format=response_format(profile), enable_search=False, temperature=0,
                stream=False, base_address=profile.base_address,
                session=SinglePost(session, profile.base_address + profile.path, self.on_attempt), **options,
            )
        return parse_response(response)


def response_format(profile):
    if profile.response_format == "json_schema":
        from .model_contract import active_schema
        name = "sxufe_" + profile.schema_version.split(".")[0].replace("-", "_")
        if profile.schema_version == "qa-narrative-v2.1.0":
            name += "_2_1"
        if profile.schema_version == "qa-web-grounding-v1.1.0":
            name += "_1_1"
        if profile.schema_version == COMPACT_FLASH_PROFILE.schema_version:
            name += "_1"
        return {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": active_schema.get() or schema_for(profile.schema_version)}}
    return {"type": "json_object"}


def make_generation_client(api_key, *, provider=DEFAULT_PROFILE.provider, model=MODEL, approved=False, on_attempt=None, schema_version=None, thinking_budget=0):
    from dashscope import Generation as TextGeneration, MultiModalConversation

    if schema_version is None and (provider, model) == (DEFAULT_PROFILE.provider, DEFAULT_PROFILE.model):
        schema_version = DEFAULT_PROFILE.schema_version
    profile = PROFILES.get((provider, model))
    if profile is None:
        raise ValueError("Unknown generation provider and model profile")
    if type(thinking_budget) is not int or not 0 <= thinking_budget <= 2048:
        raise ValueError('Thinking budget must be an integer from 0 to 2048')
    if thinking_budget and model not in {'qwen3.8-flash', 'qwen3.7-plus'}:
        raise ValueError('Thinking mode is not configured for this model')
    if schema_version is not None:
        if profile.response_format != "json_schema":
            if schema_version != profile.schema_version:
                raise ValueError("Profile schema mismatch")
        else:
            schema_for(schema_version)
        from .generation_config import (NARRATIVE_FLASH_PROFILE, SCOPED_FLASH_PROFILE, CONVERSATION_FLASH_PROFILE,
                                        WEB_GENERATED_PROFILE, WEB_REVIEW_V1_PROFILE, WEB_REVIEW_PROFILE,
                                        ATOMIC_PROFILE, ATOMIC_REVIEW_PROFILE, ATOMIC_PLAN_PROFILE, INVENTORY_PROFILE)
        candidates = {p.schema_version: p for p in (COMPACT_FLASH_PROFILE, SOURCE_FLASH_PROFILE, EVIDENCE_FLASH_PROFILE,
                      NARRATIVE_FLASH_PROFILE, SCOPED_FLASH_PROFILE, CONVERSATION_FLASH_PROFILE,
                      WEB_GENERATED_PROFILE, WEB_REVIEW_V1_PROFILE, WEB_REVIEW_PROFILE,
                      ATOMIC_PROFILE, ATOMIC_REVIEW_PROFILE, ATOMIC_PLAN_PROFILE, INVENTORY_PROFILE)}
        candidates['qa-web-atomic-review-v1.2.0']=ATOMIC_REVIEW_PROFILE
        candidates['qa-web-atomic-review-v1.3.0']=ATOMIC_REVIEW_PROFILE
        candidates['qa-web-atomic-review-v1.4.0']=ATOMIC_REVIEW_PROFILE
        candidates['qa-web-atomic-review-v1.5.0']=replace(ATOMIC_REVIEW_PROFILE,max_output_tokens=4096)
        candidates['qa-web-atomic-review-v1.6.0']=replace(ATOMIC_REVIEW_PROFILE,max_output_tokens=6144)
        candidates['qa-web-atomic-review-v1.7.0']=replace(ATOMIC_REVIEW_PROFILE,max_output_tokens=6144)
        candidates['qa-web-source-coverage-v1.0.0']=ATOMIC_PLAN_PROFILE
        candidates['qa-web-atomic-v1.0.0']=ATOMIC_PROFILE
        profile = replace(candidates.get(schema_version) or profile, schema_version=schema_version, model=model)
    profile = replace(profile, thinking_budget=thinking_budget)
    sdk = MultiModalConversation if profile.multimodal else TextGeneration
    transport = DashScopeGenerationTransport(sdk.call, api_key, profile=profile, approved=approved, on_attempt=on_attempt)
    return LLMClient(transport, provider=provider, model=model, timeout=profile.timeout, schema_version=profile.schema_version,
                     max_input_tokens=profile.max_input_tokens, max_output_tokens=profile.max_output_tokens,
                     context_window=profile.context_window)


def parse_response(response):
    if response.status_code != 200:
        raise GenerationError(f"provider_http_{response.status_code}" if type(response.status_code) is int else "provider_error")
    usage = response.usage or {}
    input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
    if any(type(count) is not int or count < 0 for count in (input_tokens, output_tokens)):
        raise GenerationError("usage_unavailable")
    choices = (response.output or {}).get("choices") or []
    meta = Generation("", input_tokens, output_tokens)
    if len(choices) != 1:
        raise GenerationError("provider_response_invalid", generation=meta)
    choice = choices[0]
    if choice.get("finish_reason") != "stop":
        raise GenerationError("generation_incomplete", generation=meta)
    content = (choice.get("message") or {}).get("content")
    if isinstance(content, list) and all(isinstance(part, dict) and isinstance(part.get("text"), str) for part in content):
        content = "".join(part["text"] for part in content)
    if not isinstance(content, str) or not content.strip():
        raise GenerationError("provider_response_invalid", generation=meta)
    return replace(meta, content=content)
