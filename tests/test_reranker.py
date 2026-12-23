import json
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.hybrid_search import HybridRetriever
from src.reranker import DashScopeRerankTransport, Reranker, RerankError


def candidate(name):
    return {"chunk": {"chunk_id": name, "text": name, "pdf_pages": [1, 2]}, "rrf_rank": 1}


class RerankerTests(unittest.TestCase):
    def test_rank_all_then_slice_and_keep_chunk_identity(self):
        rows = [candidate("a"), candidate("b")]
        backend = Mock(return_value=[{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.8}])
        result = Reranker(backend).rank("q", rows, top_k=1)
        backend.assert_called_once_with("q", ["a", "b"], timeout=30)
        self.assertIs(result[0]["chunk"], rows[1]["chunk"])
        self.assertEqual((result[0]["rerank_rank"], result[0]["rerank_score"]), (1, 0.9))

    def test_empty_or_invalid_input_stays_local(self):
        backend = Mock()
        ranker = Reranker(backend)
        self.assertEqual(ranker.rank("q", []), [])
        with self.assertRaises(ValueError):
            ranker.rank("q", [candidate("x" * 4001)])
        backend.assert_not_called()

    def test_invalid_indices_and_scores_fail_even_outside_context(self):
        rows = [candidate("a"), candidate("b")]
        for indices in ((0,), (0, 0), (0, 2), (0, -1), (0, True), (0, 1, 2)):
            with self.subTest(indices=indices), self.assertRaises(RerankError):
                Reranker(Mock(return_value=[{"index": i, "relevance_score": 1.0} for i in indices])).rank("q", rows, top_k=1)
        for score in (float("nan"), float("inf"), True, "0.5"):
            with self.subTest(score=score), self.assertRaises(RerankError):
                Reranker(Mock(return_value=[{"index": 0, "relevance_score": score}])).rank("q", rows[:1])

    def test_timeout_and_exception_are_sanitized_without_retry(self):
        for error in (TimeoutError("secret"), RuntimeError("secret")):
            backend = Mock(side_effect=error)
            with self.assertRaises(RerankError) as caught:
                Reranker(backend).rank("q", [candidate("a")])
            self.assertNotIn("secret", str(caught.exception))
            self.assertEqual(backend.call_count, 1)

    def test_dashscope_adapter_default_denies_and_mock_request_is_minimal(self):
        sdk = Mock(return_value=SimpleNamespace(status_code=200, output=SimpleNamespace(results=[{"index": 0, "relevance_score": 0.9}])))
        transport = DashScopeRerankTransport(sdk, "fixture", workspace="fixture")
        with self.assertRaises(PermissionError):
            transport("q", ["a"], timeout=30)
        sdk.assert_not_called()
        transport = DashScopeRerankTransport(sdk, "fixture", workspace="fixture", approved=True)
        self.assertEqual(Reranker(transport).rank("q", [candidate("a")], top_k=10)[0]["rerank_score"], 0.9)
        self.assertEqual(sdk.call_args.kwargs["top_n"], 1)
        self.assertFalse(sdk.call_args.kwargs["return_documents"])
        self.assertEqual(sdk.call_args.kwargs["base_address"], "https://fixture.cn-beijing.maas.aliyuncs.com/api/v1")

    def test_hybrid_reranks_full_fusion_pool_before_context_cut(self):
        def lane(query, *, top_k):
            return [{"chunk": candidate("a")["chunk"], "rank": 1, "score": 9},
                    {"chunk": candidate("b")["chunk"], "rank": 2, "score": 1}]
        backend = Mock(return_value=[{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.8}])
        result = HybridRetriever(lane, lambda *a, **k: [], reranker=Reranker(backend)).search("q", top_k=1)
        self.assertEqual(len(result["fused"]), 2)
        self.assertEqual(len(result["reranked"]), 2)
        self.assertEqual(result["context"][0]["chunk"]["chunk_id"], "b")

    def test_installed_sdk_with_simulated_http_response(self):
        from dashscope import TextReRank
        from requests import Response

        response = Response()
        response.status_code = 200
        response._content = json.dumps({"output": {"results": [{"index": 0, "relevance_score": 0.8}]}}).encode()
        logger = logging.getLogger("dashscope")
        previous = logger.disabled
        with patch("requests.Session") as factory:
            post = factory.return_value.__enter__.return_value.post
            post.side_effect = lambda *args, **kwargs: self._mock_response(logger, response)
            transport = DashScopeRerankTransport(TextReRank.call, "fixture", workspace="fixture", approved=True)
            ranked = Reranker(transport, timeout=7).rank("q", [candidate("a")])

        self.assertEqual(ranked[0]["rerank_score"], 0.8)
        self.assertIs(logger.disabled, previous)
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], transport.base_address + "/services/rerank/text-rerank/text-rerank")
        self.assertEqual(post.call_args.kwargs["timeout"], 7)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        self.assertEqual(json.loads(post.call_args.kwargs["data"])["input"], {"query": "q", "documents": ["a"]})

    def _mock_response(self, logger, response):
        self.assertTrue(logger.disabled)
        return response

    def test_sdk_connection_retry_does_not_resend(self):
        from dashscope import TextReRank
        from requests.exceptions import ConnectionError

        with patch("requests.Session") as factory:
            post = factory.return_value.__enter__.return_value.post
            post.side_effect = ConnectionError("sensitive exception detail")
            transport = DashScopeRerankTransport(TextReRank.call, "fixture", workspace="fixture", approved=True)
            with self.assertRaises(RerankError) as caught:
                Reranker(transport).rank("q", [candidate("a")])
        self.assertNotIn("sensitive", str(caught.exception))
        post.assert_called_once()
