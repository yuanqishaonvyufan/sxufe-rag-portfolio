from unittest import TestCase
from src.linked_context import expand_linked_context,expand_short_document_context


class LinkedContextTests(TestCase):
    def test_short_top_document_is_completed_without_altering_chunks(self):
        a={'chunk_id':'a','document_id':'one','text':'申请条件'}
        b={'chunk_id':'b','document_id':'one','text':'未命中的材料和条件'}
        c={'chunk_id':'c','document_id':'two','text':'其他文件'}
        result=expand_short_document_context({'context':[{'chunk':a},{'chunk':c}]},dict(a=a,b=b,c=c))
        self.assertEqual([h['chunk']['chunk_id'] for h in result['context']],['a','c','b'])
        self.assertIs(result['context'][-1]['chunk'],b)

    def test_parent_expansion_is_byte_bounded_and_never_crosses_document_identity(self):
        a={'chunk_id':'a','document_id':'one','text':'中'*10}
        b={'chunk_id':'b','document_id':'one','text':'中'*10}
        hits={'context':[{'chunk':a}]}
        self.assertEqual(expand_short_document_context(hits,dict(a=a,b=b),max_document_bytes=59),hits)
        result=expand_short_document_context(hits,dict(a=a,b=b),max_document_bytes=60)
        self.assertEqual(len(result['context']),2)

    def test_parent_chunks_have_priority_over_other_documents_when_bounded(self):
        a={'chunk_id':'a','document_id':'one','text':'甲'}
        b={'chunk_id':'b','document_id':'one','text':'乙'}
        c={'chunk_id':'c','document_id':'two','text':'丙'}
        result=expand_short_document_context({'context':[{'chunk':a},{'chunk':c}]},dict(a=a,b=b,c=c),limit=2)
        self.assertEqual([h['chunk']['chunk_id'] for h in result['context']],['a','b'])
    def test_only_explicit_same_document_links_are_expanded(self):
        a={'chunk_id':'a','document_id':'one','related_chunk_ids':['b','c','missing']}
        b={'chunk_id':'b','document_id':'one'};c={'chunk_id':'c','document_id':'two'}
        result=expand_linked_context({'context':[{'chunk':a}]},{'a':a,'b':b,'c':c})
        self.assertEqual([h['chunk']['chunk_id'] for h in result['context']],['a','b'])

    def test_expansion_is_bounded_and_keeps_identity(self):
        a={'chunk_id':'a','document_id':'one','related_chunk_ids':['b']}
        b={'chunk_id':'b','document_id':'one'}
        result=expand_linked_context({'context':[{'chunk':a},{'chunk':b}]},{'a':a,'b':b},limit=1)
        self.assertEqual(len(result['context']),1)
