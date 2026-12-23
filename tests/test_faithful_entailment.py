import json
from unittest import TestCase
from unittest.mock import Mock

from src.atomic_web_qa import messages_for
from src.faithful_entailment import review_truth, quantity_anchor_failures
from src.llm_client import Generation
from src.citation_validator import AnswerFormatError


class QuotedTruthTests(TestCase):
    def packet(self):
        return {'facts': [{'fact_id': 'F1', 'text': '审批总时长为三个工作日。', 'citations': [{'evidence_id': 'E01'}]}],
                'sources': [{'evidence_id': 'E01', 'text': '材料齐全后，审批总时长为三个工作日。'}]}

    def decision(self, quote='Q2', preserved=True):
        return {'verdict': 'supported', 'scope_preserved': preserved,'is_quantity':True,
                'statement_scope': '审批总时长', 'source_scope': '审批总时长', 'reason': '原文与事实口径一致。',
                'source_quotes': [quote]}

    def review(self, decision):
        records = []
        call = Mock(return_value=Generation(json.dumps({'checks': {'F1': decision}}, ensure_ascii=False), 100, 80))
        result = review_truth(self.packet(), call, messages_for, records)
        self.assertNotIn('question', json.loads(call.call_args.args[0][1]['content']))
        return result, records

    def test_supported_fact_requires_a_literal_quote(self):
        result, records = self.review(self.decision())
        self.assertTrue(result[0]['entailed'])
        self.assertEqual(records[0]['invalid_source_quotes'], [])

    def test_similar_but_invented_quote_cannot_support_a_fact(self):
        with self.assertRaises(AnswerFormatError):self.review(self.decision('invented-quote'))

    def test_scope_mismatch_overrides_supported_verdict(self):
        decision = self.decision(preserved=False)
        decision['statement_scope'] = '审批中的签字时间'
        result, _ = self.review(decision)
        self.assertFalse(result[0]['conditions_preserved'])
        self.assertEqual(result[0]['reason'], 'condition_mismatch')

    def test_extra_fact_id_is_not_silently_accepted(self):
        call = Mock(return_value=Generation(json.dumps({'checks': {'F1': self.decision(), 'F2': self.decision()}}), 1, 1))
        with self.assertRaises(AnswerFormatError): review_truth(self.packet(), call, messages_for, [])

    def test_no_selected_source_cannot_support_a_fact(self):
        decision=self.decision()
        decision['source_quotes']=[]
        result,_=self.review(decision)
        self.assertFalse(result[0]['entailed'])

    def test_quantity_anchor_guard_preserves_generic_metric_and_ignores_source_ids(self):
        sources=[{'policy_version':'审办〔2020〕8号','article_id':'第七条'}]
        quotes=[{'quote':'办理总时长 12 天。'}]
        self.assertEqual(quantity_anchor_failures('按审办〔2020〕8号第七条，办理总时长为12天。',quotes,sources),[])
        self.assertEqual(quantity_anchor_failures('审核子环节时间为12天。',quotes,sources),['12'])
        self.assertEqual(quantity_anchor_failures('办理总时长为13天。',quotes,sources),[]) # Independent semantic review checks changed values.

    def test_quantity_guard_keeps_list_markers_and_measurements_separate(self):
        quotes=[{'quote':'备注：1. 一学期累计超过1个月须办理变更。'}]
        self.assertEqual(quantity_anchor_failures('一学期累计超过1个月须办理变更。',quotes,[]),[])
