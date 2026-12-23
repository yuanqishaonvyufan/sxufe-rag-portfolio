"""Rank a whole candidate pool once, then take the desired context prefix."""

import math
import re
from collections.abc import Mapping
from numbers import Real

from .dashscope_http import SinglePost, quiet_sdk

MODEL = "qwen3-rerank"
BEIJING_BASE_ADDRESS = "https://dashscope.aliyuncs.com/api/v1"
MAX_DOCUMENTS = 500
MAX_ITEM_BYTES = 4000
MAX_REQUEST_BYTES = 120_000


class RerankError(RuntimeError):
    pass


def input_size(query: str, documents: list[str]) -> int:
    return len(query.encode("utf-8")) * len(documents) + sum(len(doc.encode("utf-8")) for doc in documents)


def validate_input(query, documents):
    if len(documents) > MAX_DOCUMENTS:
        raise ValueError("Too many rerank documents")
    for text in (query, *documents):
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_ITEM_BYTES:
            raise ValueError("Rerank input is blank or exceeds the local UTF-8 byte limit")
    if input_size(query, documents) > MAX_REQUEST_BYTES:
        raise ValueError("Rerank input exceeds the local request byte limit")


def map_results(candidates, results):
    if not isinstance(results, (list, tuple)) or len(results) != len(candidates):
        raise RerankError("Incomplete rerank results")
    seen, ranked = set(), []
    for rank, item in enumerate(results, 1):
        if not isinstance(item, Mapping):
            raise RerankError("Invalid rerank result")
        index, score = item.get("index"), item.get("relevance_score")
        if type(index) is not int or not 0 <= index < len(candidates) or index in seen:
            raise RerankError("Invalid or duplicate rerank index")
        if isinstance(score, bool) or not isinstance(score, Real) or not math.isfinite(score):
            raise RerankError("Invalid rerank score")
        seen.add(index)
        ranked.append({**candidates[index], "rerank_rank": rank, "rerank_score": float(score)})
    return ranked


class Reranker:
    def __init__(self, transport, *, timeout: float = 30):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Rerank timeout must be positive")
        self.transport, self.timeout = transport, timeout

    def rank(self, query, candidates, *, top_k: int | None = None) -> list[dict]:
        if top_k is not None and (type(top_k) is not int or top_k < 1):
            raise ValueError("Context top_k must be positive")
        if not candidates:
            return []
        documents = [candidate["chunk"]["text"] for candidate in candidates]
        validate_input(query, documents)
        try:
            results = self.transport(query, documents, timeout=self.timeout)
        except (PermissionError, RerankError):
            raise
        except Exception as error:
            timeout = isinstance(error, TimeoutError) or type(error).__name__ in {"Timeout", "ReadTimeout", "ConnectTimeout"}
            raise RerankError("Rerank request timed out" if timeout else "Rerank request failed") from None
        return map_results(candidates, results)[:top_k]


class DashScopeRerankTransport:
    """TextReRank adapter. A caller must explicitly enable an authorized run."""

    def __init__(self, sdk_call, api_key: str, *, workspace: str | None = None, approved: bool = False, on_event=None):
        if not api_key.strip() or (workspace is not None and not re.fullmatch(r"[a-z0-9-]+", workspace)):
            raise ValueError("A Beijing credential and a valid workspace if specified are required")
        self.sdk_call, self._api_key, self.approved = sdk_call, api_key, approved
        self.base_address = BEIJING_BASE_ADDRESS if workspace is None else f"https://{workspace}.cn-beijing.maas.aliyuncs.com/api/v1"
        self.on_event = on_event

    def __call__(self, query, documents, *, timeout):
        if self.approved is not True:
            raise PermissionError("Cloud rerank is awaiting explicit approval")
        from requests import Session

        with Session() as session:
            session.trust_env = False
            single_post = SinglePost(session, self.base_address + "/services/rerank/text-rerank/text-rerank", self.on_event)
            with quiet_sdk():
                response = self.sdk_call(
                    model=MODEL, api_key=self._api_key, query=query, documents=documents,
                    top_n=len(documents), return_documents=False, request_timeout=timeout,
                    base_address=self.base_address, session=single_post,
                )
        if self.on_event is not None:
            usage = getattr(response, "usage", None)
            tokens = getattr(usage, "total_tokens", None)
            self.on_event({"event": "provider_response", "status_code": response.status_code,
                           "total_tokens": tokens if type(tokens) is int and tokens > 0 else None})
        if response.status_code != 200:
            raise RerankError("Rerank service returned a non-success status")
        return response.output.results
