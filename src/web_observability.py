"""Small request-local tracing helpers shared by the API and model adapter."""

import re
from contextvars import ContextVar

request_id = ContextVar("web_request_id", default=None)
provider_usage = ContextVar("web_provider_usage", default=None)


def record_usage(key, value):
    usage = provider_usage.get()
    if usage is not None and type(value) is int and value >= 0:
        usage[key] = usage.get(key, 0) + value


def redact(text):
    text = re.sub(r"(?i)\b(?:sk-[a-z0-9_-]{8,}|bearer\s+\S+)", "[已隐藏凭证]", text)
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[已隐藏邮箱]", text)
    return re.sub(r"(?<!\d)(?:\d{17}[\dXx]|1[3-9]\d{9})(?!\d)", "[已隐藏号码]", text)
