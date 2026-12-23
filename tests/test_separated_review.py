import json
from unittest import TestCase
from unittest.mock import Mock
from src.atomic_web_qa import AtomicWebQA,messages_for
from src.separated_review import review_separately
from src.llm_client import Generation,GenerationError
from tests.test_atomic_web_qa import sample_chunk


class SeparatedReviewTests(TestCase):
    def setUp(self):
        self.truth={'checks':[{'fact_id':'F1','verdict':'supported','relevant':True}],
                    'coverage':[],'question_gaps':[]}
        self.coverage={'checks':[],'coverage':[{'requirement_id':'Q1','status':'complete',
                        'fact_ids':['F1'],'reason':'原文及事实覆盖所问条件。','part_statuses':[]}],'question_gaps':[]}
        self.packet={'question':'申请条件？','requirements':[{'requirement_id':'Q1','label':'条件'}],
                     'facts':[{'fact_id':'F1','text':'申请人须为在册成员。','citations':[{'evidence_id':'E01'}]}],
                     'sources':[{'evidence_id':'E01','text':'申请人须为在册成员。'}]}

    def test_truth_receives_no_question_or_coverage_hints(self):
        call=Mock(side_effect=[Generation(json.dumps(self.truth),0,0),Generation(json.dumps(self.coverage),0,0)])
        records=[];review,error=review_separately(self.packet,call,messages_for,records)
        truth=json.loads(call.call_args_list[0].args[0][1]['content'])
        self.assertEqual(set(truth),{'facts','sources'})
        self.assertTrue(review['checks'][0]['entailed']);self.assertIsNone(error)
        self.assertEqual(len(records),2)

    def test_coverage_sees_only_independently_supported_facts(self):
        self.truth['checks'][0]['verdict']='condition_mismatch'
        call=Mock(side_effect=[Generation(json.dumps(self.truth),0,0),Generation(json.dumps(self.coverage),0,0)])
        review,_=review_separately(self.packet,call,messages_for,[])
        self.assertFalse(review['checks'][0]['entailed'])
        self.assertEqual(json.loads(call.call_args.args[0][1]['content'])['facts'],[])

    def test_coverage_failure_preserves_truth_and_never_retries(self):
        for failure in [GenerationError('timeout'),ValueError('invalid')]:
            with self.subTest(failure=type(failure).__name__):
                call=Mock(side_effect=[Generation(json.dumps(self.truth),0,0),failure])
                review,error=review_separately(self.packet,call,messages_for,[])
                self.assertTrue(review['checks'][0]['entailed'])
                self.assertFalse(review['coverage'][0]['answered'])
                self.assertIs(error,failure);self.assertEqual(call.call_count,2)

    def test_truth_failure_stops_without_coverage_call(self):
        call=Mock(side_effect=GenerationError('timeout'))
        with self.assertRaises(GenerationError):review_separately(self.packet,call,messages_for,[])
        self.assertEqual(call.call_count,1)

    def test_one_missing_clause_prevents_a_complete_label(self):
        self.packet['coverage_targets']=[{'requirement_id':'Q1','parts':['甲要求','乙要求']}]
        self.coverage['coverage'][0]['part_statuses']=[1,0]
        call=Mock(side_effect=[Generation(json.dumps(self.truth),0,0),Generation(json.dumps(self.coverage),0,0)])
        review,error=review_separately(self.packet,call,messages_for,[])
        self.assertIsNone(error)
        self.assertFalse(review['coverage'][0]['answered'])
        self.assertTrue(review['coverage'][0]['recoverable'])

    def test_skipped_clause_audit_keeps_truth_but_reports_incomplete_review(self):
        self.packet['coverage_targets']=[{'requirement_id':'Q1','parts':['甲要求','乙要求']}]
        self.coverage['coverage'][0]['part_statuses']=[1]
        call=Mock(side_effect=[Generation(json.dumps(self.truth),0,0),Generation(json.dumps(self.coverage),0,0)])
        review,error=review_separately(self.packet,call,messages_for,[])
        self.assertIsNone(error)
        self.assertEqual(review['coverage_validation_failures'],['Q1'])
        self.assertTrue(review['checks'][0]['entailed'])
        self.assertFalse(review['coverage'][0]['answered'])

    def test_irrelevant_parent_needs_no_clause_completion_claim(self):
        self.packet['coverage_targets']=[{'requirement_id':'Q1','parts':['甲要求','乙要求']}]
        self.coverage['coverage'][0].update(status='not_applicable',fact_ids=[],part_statuses=[])
        call=Mock(side_effect=[Generation(json.dumps(self.truth),0,0),Generation(json.dumps(self.coverage),0,0)])
        review,error=review_separately(self.packet,call,messages_for,[])
        self.assertIsNone(error)
        self.assertFalse(review['coverage'][0]['applicable'])
        self.assertEqual(review['coverage_validation_failures'],[])

    def test_complete_answer_accounts_for_three_real_requests(self):
        payload={'scope':'IN_SCOPE','requirements':self.packet['requirements'],
                 'facts':[{'fact_id':'F1','text':'申请人须为在册成员。','requirement_ids':['Q1'],
                           'evidence':[{'evidence_id':'E01'}]}]}
        client=Mock(model='test',provider='test')
        client.generate.return_value=Generation(json.dumps(payload),100,40)
        reviewer=Mock();reviewer.generate.side_effect=[Generation(json.dumps(self.truth),80,10),
                                                     Generation(json.dumps(self.coverage),90,20)]
        result=AtomicWebQA(client,reviewer,separate_review=True,source_inventory=Mock(
            generate=Mock(side_effect=GenerationError('inventory_not_warmed')))).answer(
                '申请条件？','申请条件？',[],{'context':[{'chunk':sample_chunk()}]})
        self.assertEqual(result['usage']['generation_requests'],3)
        self.assertEqual(len(result['claims']),1)
        self.assertEqual(result['review_mode'],'separate_entailment_and_coverage')
