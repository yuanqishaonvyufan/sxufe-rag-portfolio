"""独立BM25检索。运行 python -m src.bm25_search --query '开题报告' --top-k 5。"""

import argparse
import json
from pathlib import Path

from rank_bm25 import BM25Okapi

from .chinese_tokenizer import ChineseTokenizer

ROOT = Path(__file__).resolve().parents[1]


def load_chunks(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def indexed_text(chunk: dict) -> str:
    text = chunk["text"]
    parts = [text]
    for field in ("document_title", "policy_version", "chapter"):
        value = chunk.get(field)
        if value and "".join(value.split()) not in "".join(text.split()) and value not in parts:
            parts.append(value)
    return "\n".join(parts)


def unique_chunks(chunks: list[dict]) -> list[dict]:
    unique = {}
    for chunk in chunks:
        key = chunk["chunk_id"]
        if key in unique and unique[key] != chunk:
            raise ValueError(f"相同Chunk ID的内容或元数据冲突：{key}")
        if chunk["text"].strip():
            unique.setdefault(key, chunk)
    return list(unique.values())


class BM25Index:
    def __init__(self, chunks: list[dict], tokenizer: ChineseTokenizer | None = None):
        self.chunks = unique_chunks(chunks)
        self.tokenizer = tokenizer or ChineseTokenizer()
        self.corpus_tokens = [self.tokenizer.tokenize(indexed_text(chunk)) for chunk in self.chunks]
        self.token_sets = [set(tokens) for tokens in self.corpus_tokens]
        self.model = BM25Okapi(self.corpus_tokens) if any(self.corpus_tokens) else None

    def search(self, query: str, top_k: int = 5) -> list[dict]:
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k必须为正整数")
        tokens = self.tokenizer.tokenize(query)
        if not tokens or self.model is None:
            return []
        scores = self.model.get_scores(tokens)
        # 明确过滤无词项交集的候选；不把BM25分数正负当作可答性阈值。
        candidates = [i for i, terms in enumerate(self.token_sets) if terms.intersection(tokens)]
        candidates.sort(key=lambda i: (-float(scores[i]), self.chunks[i]["chunk_id"]))
        return [{"chunk": self.chunks[i], "rank": rank, "score": float(scores[i])} for rank, i in enumerate(candidates[:top_k], 1)]


def result_records(query: str, tokens: list[str], hits: list[dict]) -> list[dict]:
    rows = []
    for hit in hits:
        chunk = hit["chunk"]
        rows.append({"query": query, "tokens": tokens, "rank": hit["rank"], "score": hit["score"], **{field: chunk.get(field) for field in ("chunk_id", "source_file", "pdf_pages", "section", "article_id")}, "chunk": chunk, "status": "matched"})
    return rows or [{"query": query, "tokens": tokens, "chunk_id": None, "rank": None, "score": None, "source_file": None, "pdf_pages": [], "section": None, "article_id": None, "chunk": None, "status": "empty_query" if not tokens else "no_matches"}]


def append_records(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", required=True)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--chunks", type=Path, default=ROOT / "knowledge_base/chunks.jsonl")
    parser.add_argument("--log-file", type=Path, default=ROOT / "outputs/bm25_queries.jsonl")
    args = parser.parse_args()
    index = BM25Index(load_chunks(args.chunks))
    rows = result_records(args.query, index.tokenizer.tokenize(args.query), index.search(args.query, args.top_k))
    append_records(args.log_file, rows)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
