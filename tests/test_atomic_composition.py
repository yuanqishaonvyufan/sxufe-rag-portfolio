"""Production atomic retrieval cannot call the historical policy-specific expansion."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
from src.web_rag import LiveRAG
from src.qa_display import build_display_response


class AtomicCompositionTests(TestCase):
    def test_broad_query_uses_generic_retriever_with_no_fixed_school_facets(self):
        with TemporaryDirectory() as temp,patch.dict('os.environ',{'SXUFE_QA_ENGINE':'atomic'}):
            rag=LiveRAG(Path(temp),Path(temp)/'events.jsonl')
            rag.initialize=Mock();rag.log=Mock();rag._originals={}
            retriever=Mock();retriever.search.return_value={'context':[]}
            qa=Mock();qa.answer.return_value={**build_display_response(),
                'model':'test','scope_status':'IN_SCOPE','evidence_status':'INSUFFICIENT_EVIDENCE',
                'usage':{'input_tokens':0,'output_tokens':0},'latency_ms':{}}
            rag._pipeline=(retriever,qa)
            question='毕业需要哪些要求？'
            rag._resolver=Mock();rag._resolver.resolve.return_value={'question':question,'action':'new_topic',
                'history':[],'usage':{'input_tokens':0,'output_tokens':0},'elapsed_ms':0}
            with patch('src.web_rag.search_evidence',side_effect=AssertionError('Legacy policy branch used')):
                rag.answer(question,[])
            retriever.search.assert_called_once_with(question,top_k=10)
