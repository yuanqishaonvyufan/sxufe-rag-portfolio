"""只操作隔离的新Collection；SDK延迟导入，默认无连接或写入副作用。"""

import json
import math
import os
import re
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256

from .embedding import EmbeddingProfile, unit_vector

METADATA_FIELDS = ("document_id", "source_file", "pdf_pages", "section", "article_id", "version_status", "applicable_cohort", "effective_status")
INDEX_NAME = "sxufe_embedding_cosine_idx"


def corpus_fingerprint(chunks: list[dict]) -> str:
    text = json.dumps(sorted(chunks, key=lambda chunk: chunk["chunk_id"]), sort_keys=True, ensure_ascii=False, allow_nan=False)
    return sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class StoreSettings:
    collection_name: str = "sxufe_rag_stage10_v1"
    profile: EmbeddingProfile = field(default_factory=EmbeddingProfile)
    corpus_sha256: str = ""
    timeout: float = 15

    def __post_init__(self):
        if not re.fullmatch(r"sxufe_rag_stage10_v[1-9]\d*", self.collection_name):
            raise ValueError("Collection名称必须属于本项目独立版本命名空间")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("Milvus超时必须为正数")

    @property
    def description(self):
        return f"sxufe_stage10_schema1|profile={self.profile.fingerprint}|corpus={self.corpus_sha256}"


def schema_fields(profile: EmbeddingProfile, types) -> list[dict]:
    fields = [
        {"field_name": "chunk_id", "datatype": types.VARCHAR, "max_length": 64, "is_primary": True},
        {"field_name": "vector", "datatype": types.FLOAT_VECTOR, "dim": profile.dimension},
        {"field_name": "pdf_pages", "datatype": types.JSON},
        {"field_name": "payload", "datatype": types.JSON},
    ]
    for name, length in (("document_id", 64), ("source_file", 1024), ("section", 4096), ("article_id", 64), ("version_status", 128), ("applicable_cohort", 512), ("effective_status", 128)):
        fields.append({"field_name": name, "datatype": types.VARCHAR, "max_length": length, "nullable": name in ("section", "article_id", "applicable_cohort")})
    return fields


def validate_id(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Chunk/document ID必须为SHA-256格式")


def checked_unit_vector(vector, dimension: int) -> list[float]:
    normalized = unit_vector(vector, dimension)
    if any(abs(a - b) > 1e-6 for a, b in zip(normalized, vector, strict=True)):
        raise ValueError("入库和查询向量必须经过相同的L2处理")
    return [float(value) for value in vector]


def entity_row(chunk: dict, vector: list[float], dimension: int) -> dict:
    validate_id(chunk["chunk_id"])
    validate_id(chunk["document_id"])
    for name in METADATA_FIELDS:
        if name not in chunk:
            raise ValueError(f"Chunk缺少元数据字段：{name}")
    if chunk.get('source_format', 'pdf') == 'pdf':
        if not chunk["pdf_pages"] or any(type(page) is not int or page < 1 for page in chunk["pdf_pages"]):
            raise ValueError("PDF物理页数组非法")
    else:
        from .source_locations import validate_locator
        if chunk['pdf_pages'] or not chunk.get('source_locators'):
            raise ValueError('Native document needs true source locations, not PDF pages')
        for locator in chunk['source_locators']:
            validate_locator(locator)
    vector = checked_unit_vector(vector, dimension)
    for name, limit in (("source_file", 1024), ("section", 4096), ("article_id", 64), ("version_status", 128), ("applicable_cohort", 512), ("effective_status", 128)):
        value = chunk[name]
        if value is None and name in ("section", "article_id", "applicable_cohort"):
            continue
        if not isinstance(value, str) or len(value.encode("utf-8")) > limit:
            raise ValueError(f"元数据字段类型或长度非法：{name}")
    if len(json.dumps(chunk, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 65536:
        raise ValueError("完整Chunk超过JSON字段限制，不能静默丢弃")
    return {"chunk_id": chunk["chunk_id"], "vector": list(vector), **{name: deepcopy(chunk[name]) for name in METADATA_FIELDS}, "payload": deepcopy(chunk)}


class MilvusVectorStore:
    def __init__(self, client, data_types, settings: StoreSettings, *, insert_rows=None):
        self.client, self.types, self.settings = client, data_types, settings
        self._insert_rows = insert_rows if insert_rows is not None else client.insert
        self._created, self._ready, self._written = False, False, False

    def can_insert(self) -> bool:
        return self._created and not self._written

    def create_new(self) -> None:
        name, timeout = self.settings.collection_name, self.settings.timeout
        if self._created or self._ready:
            raise FileExistsError("当前实例已绑定Collection，不能重新创建")
        if not re.fullmatch(r"[0-9a-f]{64}", self.settings.corpus_sha256):
            raise ValueError("创建前必须固定完整语料指纹")
        if self.client.has_collection(collection_name=name, timeout=timeout):
            raise FileExistsError("目标Collection已经存在，禁止重建或写入；请选择新版本或只读打开")
        schema = self.client.create_schema(auto_id=False, enable_dynamic_field=False, description=self.settings.description)
        for definition in schema_fields(self.settings.profile, self.types):
            schema.add_field(**definition)
        indexes = self.client.prepare_index_params()
        indexes.add_index(field_name="vector", index_name=INDEX_NAME, index_type="HNSW", metric_type="COSINE", params={"M": 16, "efConstruction": 64})
        self.client.create_collection(collection_name=name, schema=schema, index_params=indexes, consistency_level="Strong", timeout=timeout)
        self._created, self._ready = True, True

    def open_readonly(self) -> None:
        self._ready, self._created = False, False
        info = self.client.describe_collection(collection_name=self.settings.collection_name, timeout=self.settings.timeout)
        fields = {field["name"]: field for field in info["fields"]}
        expected = {field["field_name"] for field in schema_fields(self.settings.profile, self.types)}
        if info.get("description") != self.settings.description or not expected <= fields.keys() or int(fields.get("vector", {}).get("params", {}).get("dim", 0)) != self.settings.profile.dimension:
            raise ValueError("Collection所属项目、模型配置、语料或Schema不一致")
        index = self.client.describe_index(collection_name=self.settings.collection_name, index_name=INDEX_NAME, timeout=self.settings.timeout)
        if index.get("metric_type") != "COSINE":
            raise ValueError("Collection并非COSINE索引")
        self._ready = True

    def insert(self, chunks: list[dict], vectors: list[list[float]]) -> None:
        if not self.can_insert():
            raise PermissionError("只允许向当前实例新建的空Collection执行一次完整导入")
        if not chunks or len(chunks) != len(vectors) or corpus_fingerprint(chunks) != self.settings.corpus_sha256:
            raise ValueError("待导入语料或向量数量不一致")
        if len({chunk["chunk_id"] for chunk in chunks}) != len(chunks):
            raise ValueError("禁止重复主键")
        rows = [entity_row(chunk, vector, self.settings.profile.dimension) for chunk, vector in zip(chunks, vectors, strict=True)]
        self._written = True  # 不确定写入结果时也不自动重试，防止重复写入。
        result = self._insert_rows(collection_name=self.settings.collection_name, data=rows, timeout=self.settings.timeout)
        if result.get("insert_count") != len(rows):
            raise RuntimeError("Milvus导入计数不符，需人工核查；未自动重试或清理")

    def get(self, ids: list[str]) -> list[dict]:
        if not self._ready:
            raise PermissionError("请先新建或校验只读Collection")
        for chunk_id in ids:
            validate_id(chunk_id)
        if not ids:
            return []
        return self.client.get(collection_name=self.settings.collection_name, ids=ids, output_fields=["chunk_id", "payload", *METADATA_FIELDS], timeout=self.settings.timeout)

    def search(self, vector: list[float], top_k: int = 10) -> list[dict]:
        if not self._ready:
            raise PermissionError("请先新建或校验只读Collection")
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k必须为正整数")
        vector = checked_unit_vector(vector, self.settings.profile.dimension)
        results = self.client.search(collection_name=self.settings.collection_name, data=[vector], anns_field="vector", limit=top_k, search_params={"metric_type": "COSINE", "params": {"ef": max(64, top_k)}}, output_fields=["chunk_id", "payload", *METADATA_FIELDS], consistency_level="Strong", timeout=self.settings.timeout)
        hits = []
        for result in results[0]:
            payload, score = result["entity"]["payload"], float(result["distance"])
            primary_key = result.get("chunk_id", result.get("id"))
            if payload["chunk_id"] != primary_key or not math.isfinite(score) or not -1.000001 <= score <= 1.000001:
                raise ValueError("Milvus返回ID或余弦相似度非法")
            hits.append({"chunk": payload, "cosine_similarity": score})
        hits.sort(key=lambda hit: (-hit["cosine_similarity"], hit["chunk"]["chunk_id"]))
        if len({hit["chunk"]["chunk_id"] for hit in hits}) != len(hits):
            raise ValueError("Milvus返回重复Chunk ID，需核查数据")
        return [{**hit, "rank": rank} for rank, hit in enumerate(hits, 1)]


def connect_milvus(*, approved: bool = False):
    if not approved:
        raise PermissionError("连接本机Milvus必须由调用方显式启用")
    from pymilvus import DataType, MilvusClient

    uri = os.environ.get("SXUFE_MILVUS_URI", "http://127.0.0.1:19530")
    client = MilvusClient(uri=uri, token=os.environ.get("SXUFE_MILVUS_TOKEN", ""), db_name="default", timeout=15)
    return client, DataType
