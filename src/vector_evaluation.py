"""只比较已获得的独立向量排名；不调用模型，不运行BM25或混分。"""

import math

from .retrieval_metrics import METRIC_NAMES, retrieval_metrics


def compare_rankings(gold: dict, bm25_summary: dict, vector_rankings: dict, *, run_kind: str) -> dict:
    if run_kind not in ("mock", "real_milvus"):
        raise ValueError("必须明确标记Mock或真实Milvus运行")
    questions = gold["questions"]
    if set(vector_rankings) != {question["question_id"] for question in questions}:
        raise ValueError("向量排名与gold题号不一致")
    bm25 = {question["question_id"]: question["metrics"] for question in bm25_summary["questions"]}
    results = []
    for question in questions:
        qid = question["question_id"]
        hits = vector_rankings[qid]
        for hit in hits:
            score = hit["cosine_similarity"]
            if not math.isfinite(score) or not -1.000001 <= score <= 1.000001:
                raise ValueError("向量结果缺少有效COSINE相似度")
        metrics = retrieval_metrics([hit["chunk"]["chunk_id"] for hit in hits], {evidence["chunk_id"] for evidence in question["required_evidence"]})
        results.append({"question_id": qid, "answerability": question["answerability"], "vector_metrics": metrics, "bm25_metrics": bm25[qid]})
    macro = {}
    for name in METRIC_NAMES:
        values = [result["vector_metrics"][name] for result in results if result["vector_metrics"][name] is not None]
        macro[name] = sum(values) / len(values) if values else None
    return {"run_kind": run_kind, "questions": results, "vector_macro_metrics": macro}
