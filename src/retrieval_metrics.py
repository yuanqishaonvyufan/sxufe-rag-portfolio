"""纯检索指标：任一命中、必要证据覆盖率和首个相关排名。"""

METRIC_NAMES = ("hit@3", "hit@5", "hit@10", "recall@5", "recall@10", "mrr@10", "complete@5", "complete@10")


def retrieval_metrics(ranked_ids: list[str], required_ids: set[str]) -> dict:
    if not required_ids:
        return dict.fromkeys(METRIC_NAMES)
    ranked_ids = list(dict.fromkeys(ranked_ids))
    result = {}
    for k in (3, 5, 10):
        found = set(ranked_ids[:k]) & required_ids
        result[f"hit@{k}"] = int(bool(found))
        if k in (5, 10):
            result[f"recall@{k}"] = len(found) / len(required_ids)
            result[f"complete@{k}"] = int(found == required_ids)
    result["mrr@10"] = next((1 / rank for rank, chunk_id in enumerate(ranked_ids[:10], 1) if chunk_id in required_ids), 0.0)
    return {name: result[name] for name in METRIC_NAMES}
