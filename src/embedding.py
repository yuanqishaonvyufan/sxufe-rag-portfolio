"""独立Embedding接口；默认关闭云请求，注入Transport即可离线测试。"""

import json
import math
import os
import unicodedata
from dataclasses import asdict, dataclass
from hashlib import sha256
from numbers import Real
from pathlib import Path
from time import perf_counter
from typing import Protocol

BEIJING_ENDPOINT = "https://dashscope.aliyuncs.com/api/v1"


class EmbeddingError(RuntimeError):
    pass


@dataclass(frozen=True)
class EmbeddingProfile:
    provider: str = "dashscope"
    model: str = "text-embedding-v4"
    dimension: int = 1024
    endpoint: str = BEIJING_ENDPOINT
    normalization: str = "l2"
    preprocessing: str = "NFC_strip_v1"
    document_input: str = "title_policy_chapter_text_v1"

    def __post_init__(self):
        if type(self.dimension) is not int or self.dimension < 1:
            raise ValueError("向量维度必须为正整数")
        if self.normalization != "l2" or self.preprocessing != "NFC_strip_v1" or self.document_input != "title_policy_chapter_text_v1":
            raise ValueError("不支持该向量处理配置")
        if self.provider == "dashscope" and (self.model != "text-embedding-v4" or self.dimension not in (64, 128, 256, 512, 768, 1024, 1536, 2048) or self.endpoint != BEIJING_ENDPOINT):
            raise ValueError("首版只适配北京DashScope text-embedding-v4的明确配置")

    @property
    def fingerprint(self) -> str:
        return sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


class EmbeddingTransport(Protocol):
    def embed(self, texts: list[str], **options) -> list[list[float]]: ...


def unit_vector(vector, dimension: int) -> list[float]:
    if len(vector) != dimension or any(isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value) for value in vector):
        raise ValueError("向量维度或数值非法")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm == 0:
        raise ValueError("向量范数非法")
    return [float(value / norm) for value in vector]


class JsonCallLog:
    FIELDS = frozenset("event provider model dimension role batch_count character_count elapsed_ms status".split())

    def __init__(self, path: Path):
        self.path = path

    def __call__(self, event: dict) -> None:
        if not event.keys() <= self.FIELDS:
            raise ValueError("Embedding日志包含非允许字段")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")


class EmbeddingClient:
    def __init__(self, transport: EmbeddingTransport, profile: EmbeddingProfile | None = None, *, batch_size: int = 10, timeout: float = 30, log=None):
        if type(batch_size) is not int or not 1 <= batch_size <= 10 or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("批次必须为1—10，超时必须为正数")
        self.transport, self.profile = transport, profile or EmbeddingProfile()
        self.batch_size, self.timeout, self.log = batch_size, timeout, log

    def _prepare(self, texts: list[str]) -> list[str]:
        prepared = []
        for text in texts:
            if not isinstance(text, str):
                raise TypeError("Embedding输入必须为字符串")
            text = unicodedata.normalize("NFC", text).strip()
            if not text or len(text.encode("utf-8")) > 8000:
                raise ValueError("Embedding输入为空或超过首版8000字节保守门槛")
            prepared.append(text)
        return prepared

    def _batch(self, texts: list[str], role: str) -> list[list[float]]:
        start, status = perf_counter(), "ok"
        try:
            vectors = self.transport.embed(texts, model=self.profile.model, dimension=self.profile.dimension, text_type=role, timeout=self.timeout, endpoint=self.profile.endpoint)
            if len(vectors) != len(texts):
                raise ValueError("返回向量数量不符")
            return [unit_vector(vector, self.profile.dimension) for vector in vectors]
        except Exception as error:
            status = "timeout" if isinstance(error, TimeoutError) or type(error).__name__ in ("Timeout", "ReadTimeout", "ConnectTimeout", "APITimeoutError") else "failed"
            raise EmbeddingError("Embedding请求超时" if status == "timeout" else "Embedding请求或返回校验失败") from None
        finally:
            if self.log:
                self.log({"event": "embedding_call", "provider": self.profile.provider, "model": self.profile.model, "dimension": self.profile.dimension, "role": role, "batch_count": len(texts), "character_count": sum(map(len, texts)), "elapsed_ms": round((perf_counter() - start) * 1000, 3), "status": status})

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        texts = self._prepare(texts)
        return [vector for start in range(0, len(texts), self.batch_size) for vector in self._batch(texts[start:start + self.batch_size], "document")]

    def embed_text(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def embed_query(self, text: str) -> list[float]:
        return self._batch(self._prepare([text]), "query")[0]


class DashScopeTransport:
    def __init__(self, sdk_client, api_key: str, *, authorized: bool = False, on_usage=None):
        self.client, self._api_key, self.authorized = sdk_client, api_key, authorized
        self.on_usage = on_usage

    def embed(self, texts, *, model, dimension, text_type, timeout, endpoint=BEIJING_ENDPOINT):
        if not self.authorized:
            raise PermissionError("尚未获得知识库和查询文本的云端上传授权")
        options = dict(model=model, input=texts, api_key=self._api_key, dimension=dimension, text_type=text_type,
                       output_type="dense", request_timeout=timeout, base_address=endpoint)
        if self.on_usage is None:
            response = self.client.call(**options)
        else:
            from requests import Session
            from .dashscope_http import SinglePost, quiet_sdk

            with Session() as session, quiet_sdk():
                session.trust_env = False
                url = endpoint + "/services/embeddings/text-embedding/text-embedding"
                response = self.client.call(**options, session=SinglePost(session, url))
            usage = getattr(response, "usage", None) or {}
            self.on_usage(usage.get("total_tokens", usage.get("input_tokens")))
        if response.status_code != 200:
            raise EmbeddingError("Embedding服务未成功返回")
        rows = response.output["embeddings"]
        indices = [row["text_index"] for row in rows]
        if any(type(index) is not int for index in indices) or sorted(indices) != list(range(len(texts))):
            raise EmbeddingError("Embedding返回编号不完整")
        return [row["embedding"] for row in sorted(rows, key=lambda row: row["text_index"])]


def make_dashscope_transport(*, approved: bool = False) -> DashScopeTransport:
    if not approved:
        raise PermissionError("必须先取得明确的云端Embedding授权")
    from dashscope import TextEmbedding

    key = os.environ.get("DASHSCOPE_API_KEY")
    if not key:
        raise ValueError("尚未在本项目运行环境配置Embedding凭证")
    return DashScopeTransport(TextEmbedding, key, authorized=True)
