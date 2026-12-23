"""纯向量链路；不导入BM25，不做分数融合。"""


def embedding_text(chunk: dict) -> str:
    parts = [chunk["text"]]
    for name in ("document_title", "policy_version", "chapter"):
        value = chunk.get(name)
        if value and "".join(value.split()) not in "".join(chunk["text"].split()) and value not in parts:
            parts.append(value)
    return "\n".join(parts)


class VectorRetriever:
    def __init__(self, embedding, store, chunks: list[dict]):
        from .milvus_store import corpus_fingerprint

        if embedding.profile != store.settings.profile or corpus_fingerprint(chunks) != store.settings.corpus_sha256:
            raise ValueError("Embedding、Collection与本地语料配置不一致")
        self.embedding, self.store, self.chunks = embedding, store, chunks
        self.originals = {chunk["chunk_id"]: chunk for chunk in chunks}
        if len(self.originals) != len(chunks):
            raise ValueError("本地Chunk ID重复")

    def index_documents(self) -> None:
        if not self.store.can_insert():
            raise PermissionError("必须先明确新建隔离Collection，不能向现有Collection追加")
        vectors = self.embedding.embed_documents([embedding_text(chunk) for chunk in self.chunks])
        self.store.insert(self.chunks, vectors)

    def search(self, query: str, top_k: int = 10) -> list[dict]:
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k必须为正整数")
        if not isinstance(query, str):
            raise TypeError("查询必须为字符串")
        if not query.strip() or not self.chunks:
            return []
        return self.search_vector(self.embedding.embed_query(query), top_k)

    def search_vector(self, vector: list[float], top_k: int = 10) -> list[dict]:
        hits = self.store.search(vector, top_k)
        result = []
        for hit in hits:
            original = self.originals.get(hit["chunk"]["chunk_id"])
            if original is None or original != hit["chunk"]:
                raise ValueError("Milvus结果无法映射回完整原始Chunk")
            result.append({**hit, "chunk": original})
        return result
