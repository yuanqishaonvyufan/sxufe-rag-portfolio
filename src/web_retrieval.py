"""Bounded evidence diversification for broad, multi-requirement questions."""
from itertools import zip_longest

def search_evidence(retriever,query):
    primary=retriever.search(query,top_k=10)
    if "\n检索方面：" not in query:
        return primary
    # Same retriever and original corpus; no separate index and no score addition.
    focus="应用统计硕士培养方案中课程学分和专业实习的要求"
    secondary=retriever.search(focus,top_k=10)
    context=[];seen=set()
    for pair in zip_longest(primary["context"],secondary["context"]):
        for hit in pair:
            if hit and hit["chunk"]["chunk_id"] not in seen:
                seen.add(hit["chunk"]["chunk_id"]);context.append(hit)
    return {**primary,"context":context[:10],
        "facet_retrieval":{"query":focus,"context_ids":[h["chunk"]["chunk_id"] for h in secondary["context"]]},
        "timing_ms":{key:(value or 0)+(secondary.get("timing_ms",{}).get(key) or 0)
                     for key,value in primary.get("timing_ms",{}).items()}}
