"""Compose independent keyword and vector searches by stable Chunk ID."""

from math import isfinite
from time import perf_counter
from typing import Callable

LANE_LIMIT = 10


def merge_candidates(bm25: list[dict], vector: list[dict]) -> list[dict]:
    candidates = {}
    for hits, rank_key, input_score, output_score in (
        (bm25, "bm25_rank", "score", "bm25_score"),
        (vector, "vector_rank", "cosine_similarity", "cosine_similarity"),
    ):
        for hit in hits[:LANE_LIMIT]:
            chunk = hit["chunk"]
            chunk_id = chunk["chunk_id"]
            row = candidates.setdefault(chunk_id, {"chunk": chunk, "bm25_rank": None,
                "bm25_score": None, "vector_rank": None, "cosine_similarity": None})
            if row["chunk"] != chunk:
                raise ValueError(f"Conflicting payload for Chunk {chunk_id}")
            if row[rank_key] is not None:
                continue
            rank, score = hit["rank"], hit[input_score]
            if type(rank) is not int or not 1 <= rank <= LANE_LIMIT or not isfinite(score):
                raise ValueError("Invalid lane rank or score")
            row[rank_key], row[output_score] = rank, score
    return [{**row, "union_position": i} for i, row in enumerate(candidates.values(), 1)]


def rank_rrf(candidates: list[dict], *, k: int = 60) -> list[dict]:
    if type(k) is not int or k < 1:
        raise ValueError("RRF k must be a positive integer")
    scored = []
    for row in candidates:
        score = sum(1 / (k + rank) for rank in (row["bm25_rank"], row["vector_rank"]) if rank is not None)
        scored.append({**row, "rrf_score": score})
    scored.sort(key=lambda row: (-row["rrf_score"], row["chunk"]["chunk_id"]))
    return [{**row, "rrf_rank": i} for i, row in enumerate(scored, 1)]


class HybridRetriever:
    """Search callbacks take a question and a keyword-only top_k."""

    def __init__(self, bm25_search: Callable, vector_search: Callable, *, reranker=None, rrf_k: int = 60):
        self.bm25_search = bm25_search
        self.vector_search = vector_search
        self.reranker = reranker
        self.rrf_k = rrf_k

    def search(self, query: str, *, top_k: int = 10, fusion: str = "rrf") -> dict:
        if type(top_k) is not int or top_k < 1 or fusion not in {"union", "rrf"}:
            raise ValueError("Expected positive top_k and union or rrf fusion")
        bm25, bm25_ms = self._search_lane(self.bm25_search, query)
        vector, vector_ms = self._search_lane(self.vector_search, query)
        started = perf_counter()
        candidates = merge_candidates(bm25, vector)
        fused = rank_rrf(candidates, k=self.rrf_k) if fusion == "rrf" else candidates
        fusion_ms = (perf_counter() - started) * 1000
        reranked = None
        started = perf_counter()
        if self.reranker is not None:
            reranked = self.reranker.rank(query, fused)
        return {
            "bm25": bm25, "vector": vector, "candidates": candidates, "fused": fused,
            "reranked": reranked, "context": (fused if reranked is None else reranked)[:top_k],
            "timing_ms": {"bm25": bm25_ms, "vector": vector_ms, "merge_and_fusion": fusion_ms,
                          "reranking": (perf_counter() - started) * 1000 if reranked is not None else None},
        }

    @staticmethod
    def _search_lane(search, query):
        start = perf_counter()
        hits = search(query, top_k=LANE_LIMIT)[:LANE_LIMIT] if query.strip() else []
        return hits, (perf_counter() - start) * 1000
