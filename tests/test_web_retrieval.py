from unittest import TestCase
from unittest.mock import Mock
from src.web_retrieval import search_evidence
from src.web_observability import provider_usage,record_usage

class WebRetrievalTests(TestCase):
    def hits(self,ids):
        return {"context":[{"chunk":{"chunk_id":i}} for i in ids],"timing_ms":{"bm25":1,"vector":2}}
    def test_specific_question_keeps_original_single_search(self):
        retriever=Mock();retriever.search.return_value=self.hits(["a"])
        result=search_evidence(retriever,"专业实习多久")
        retriever.search.assert_called_once();self.assertEqual(result["context"][0]["chunk"]["chunk_id"],"a")
    def test_broad_question_diversifies_existing_search_with_stable_dedup(self):
        retriever=Mock();retriever.search.side_effect=[self.hits(["a","b"]),self.hits(["b","c"])]
        result=search_evidence(retriever,"毕业条件\n检索方面：课程与实践")
        self.assertEqual([h["chunk"]["chunk_id"] for h in result["context"]],["a","b","c"])
        self.assertEqual(result["timing_ms"]["vector"],4)
    def test_multiple_provider_usage_is_added_instead_of_overwritten(self):
        usage={};token=provider_usage.set(usage)
        try:
            record_usage("rerank_tokens",10);record_usage("rerank_tokens",20)
        finally:provider_usage.reset(token)
        self.assertEqual(usage["rerank_tokens"],30)
