import json
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

from src.atomic_web_qa import AtomicWebQA, approved_facts, coverage_results, source_plan_requirements
from src.atomic_evidence import bind_quote
from src.citation_generator import citation_matches_source
from src.llm_client import Generation, GenerationError


def review_wire(review):
    return {'checks':[{'fact_id':r['fact_id'], 'verdict':
            'contradicted' if r['contradicted'] else 'condition_mismatch' if not r['conditions_preserved'] else
            'supported' if r['entailed'] else 'unsupported','relevant':r['relevant']} for r in review['checks']],
            'coverage':[{'requirement_id':r['requirement_id'],'status':
                'not_applicable' if r.get('applicable') is False else 'complete' if r['answered'] else
                'needs_supplement' if r['recoverable'] else 'unavailable','fact_ids':r['fact_ids'],
                'reason':r.get('reason') or '原文与事实逐项对照','part_statuses':[]}
                        for r in review['coverage']], 'question_gaps':review['question_gaps']}


def sample_chunk():
    return dict(chunk_id="a" * 64, source_file="新规.pdf", pdf_pages=[2], chapter=None,
                section="申请", section_id="section:1", article_id=None, policy_version=None,
                applicable_cohort=None, issue_date=None, effective_status="unknown",
                text="申请人须为在册成员。各单位于10月8日报送。", chunk_kind="text")


class AtomicQATests(TestCase):
    def test_empty_evidence_refuses_without_generation_or_verification_calls(self):
        client, reviewer, inventory = Mock(), Mock(), Mock()
        result = AtomicWebQA(client, reviewer, separate_review=True, source_inventory=inventory).answer(
            '资料能确认什么？', '资料能确认什么？', [], {'context': []})
        self.assertEqual(result['status'], 'insufficient')
        self.assertEqual(result['claims'], [])
        client.generate.assert_not_called()
        reviewer.generate.assert_not_called()
        inventory.generate.assert_not_called()

    def setUp(self):
        self.chunk = sample_chunk()
        self.payload = {"scope": "IN_SCOPE", "requirements": [{"requirement_id": "Q1", "label": "申请条件与个人截止日"}],
            "facts": [{"fact_id": "F1", "text": "申请人须为在册成员。", "requirement_ids": ["Q1"],
                       "evidence": [{"evidence_id": "E01"}]},
                      {"fact_id": "F2", "text": "申请人须于10月8日提交。", "requirement_ids": ["Q1"],
                       "evidence": [{"evidence_id": "E01"}]}]}
        self.review = {'requirements':[{'requirement_id':'Q1','label':'申请条件与个人截止日','evidence_ids':['E01']}],
                       "checks": [dict(fact_id="F1", entailed=True, contradicted=False, conditions_preserved=True, relevant=True, reason="支持"),
                                  dict(fact_id="F2", entailed=False, contradicted=False, conditions_preserved=False, relevant=True, reason="主体不符")],
                       "coverage": [dict(requirement_id="Q1", answered=False, recoverable=False, fact_ids=["F1"], reason="个人日期不明确")]}

    def run_answer(self, review=None):
        client = Mock(model="qwen3.8-flash", provider="dashscope")
        client.generate.return_value = Generation(json.dumps(self.payload), 100, 40, 10)
        reviewer = Mock()
        reviewer.generate.return_value = Generation(json.dumps(review or self.review), 200, 50, 10)
        return AtomicWebQA(client, reviewer).answer("申请条件与个人截止日？", "同上", [], {"context": [{"chunk": self.chunk}]}), client, reviewer

    def test_bad_fact_does_not_remove_good_fact_and_gap_remains(self):
        result, _, _ = self.run_answer()
        self.assertEqual([f["fact_id"] for f in result["claims"]], ["F1"])
        self.assertIn("申请人须为在册成员", result["answer"])
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["missing_information"])
        self.assertTrue(citation_matches_source(result["citations"][0], self.chunk))

    def test_reason_text_cannot_override_negative_decision(self):
        review = deepcopy(self.review)
        review["checks"][0].update(entailed=False, reason="经重新考虑该条支持")
        result, _, _ = self.run_answer(review)
        self.assertEqual(result["claims"], [])

    def test_duplicate_check_cannot_approve(self):
        review = deepcopy(self.review)
        review["checks"].append(review["checks"][0])
        result, _, _ = self.run_answer(review)
        self.assertEqual(result["claims"], [])

    def test_coverage_cannot_use_rejected_fact(self):
        review = deepcopy(self.review)
        review["coverage"][0].update(answered=True, fact_ids=["F2"])
        result, _, _ = self.run_answer(review)
        self.assertEqual(result["coverage_items"][0]["status"], "partial")

    def test_only_source_navigation_requirements_can_be_marked_not_applicable(self):
        requirements=[{'requirement_id':'S1','label':'无关来源要点'},
                      {'requirement_id':'Q1','label':'用户明确询问但资料缺失的内容'}]
        review={'coverage':[{'requirement_id':r['requirement_id'],'applicable':False,
                            'answered':False,'recoverable':False,'fact_ids':[],'reason':''} for r in requirements]}
        rows=coverage_results(requirements,[],review)
        self.assertEqual([r['status'] for r in rows],['not_applicable','missing'])

    def test_made_up_source_rejected_before_semantic_check(self):
        self.payload["facts"] = [self.payload["facts"][0]]
        self.payload["facts"][0]["evidence"][0]["evidence_id"] = "invented"
        result, _, reviewer = self.run_answer()
        self.assertEqual(result["claims"], [])
        reviewer.generate.assert_not_called()

    def test_condition_not_preserved_even_with_entailed_flag(self):
        review = deepcopy(self.review)
        review["checks"][0]["conditions_preserved"] = False
        result, _, _ = self.run_answer(review)
        self.assertEqual(result["claims"], [])

    def test_relevance_diagnostic_cannot_turn_a_true_fact_into_false(self):
        review = deepcopy(self.review)
        review["checks"][0]["relevant"] = False
        result, _, _ = self.run_answer(review)
        self.assertEqual(result["claims"], [])
        self.assertEqual(result['fact_decisions'][0]['validation_status'],'supported')
        self.assertFalse(result['fact_decisions'][0]['review']['relevant'])

    def test_model_cannot_rewrite_program_bound_source_text(self):
        result, _, _ = self.run_answer()
        self.assertEqual(result['citations'][0]['quote'], self.chunk['text'])

    def test_empty_fact_is_rejected_without_discarding_its_valid_sibling(self):
        self.payload['facts'][1]['text'] = ''
        result, _, reviewer = self.run_answer()
        self.assertIsNone(result['failure'])
        self.assertEqual([f['fact_id'] for f in result['claims']], ['F1'])
        packet = json.loads(reviewer.generate.call_args.args[0][1]['content'])
        self.assertEqual([f['fact_id'] for f in packet['facts']], ['F1'])
        self.assertIn({'fact_id': 'F2', 'reason': 'invalid_fact_length'}, result['citation_failures'])

    def test_invalid_generation_after_planning_reports_the_generation_stage(self):
        planner = Mock()
        planner.generate.return_value = Generation(json.dumps({'scope': 'IN_SCOPE', 'source_plans': [
            {'evidence_id': 'E01', 'requirements': ['条件']}]}), 10, 10)
        client = Mock(model='qwen3.8-flash', provider='dashscope')
        client.generate.return_value = Generation('not valid JSON', 10, 10)
        result = AtomicWebQA(client, Mock(), planner=planner).answer(
            '申请', '申请', [], {'context': [{'chunk': self.chunk}]})
        self.assertEqual(result['failure']['stage'], 'answer_generation')
        client.generate.assert_called_once()

    def test_timeout_is_not_retried_or_exposed_as_draft(self):
        client = Mock(model="qwen3.8-flash", provider="dashscope")
        client.generate.side_effect = GenerationError("timeout")
        result = AtomicWebQA(client, Mock()).answer("申请", "申请", [], {"context": [{"chunk": self.chunk}]})
        self.assertFalse(result["displayable"])
        self.assertEqual(result["claims"], [])
        client.generate.assert_called_once()

    def test_review_receives_original_source_not_only_extracted_options(self):
        _, _, reviewer = self.run_answer()
        packet = json.loads(reviewer.generate.call_args.args[0][1]["content"])
        self.assertEqual(packet["sources"][0]["text"], self.chunk["text"])

    def test_source_query_uses_verified_page_metadata_without_cloud_call(self):
        result, client, reviewer = self.run_answer()
        client.reset_mock(); reviewer.reset_mock()
        answer = AtomicWebQA(client, reviewer).answer("第几页", "第几页", [], {"context": []},
            previous_citations=result["citations"], conversation={"action": "source"})
        self.assertIn("第2页", answer["answer"])
        client.generate.assert_not_called(); reviewer.generate.assert_not_called()

    def test_source_query_maps_each_verified_claim_to_its_own_source(self):
        result, client, reviewer = self.run_answer()
        client.reset_mock(); reviewer.reset_mock()
        answer = AtomicWebQA(client, reviewer).answer('哪一页？', '哪一页？', [], {'context': []},
            previous_citations=result['citations'],
            conversation={'action':'source','source_claims':result['claims']})
        self.assertIn('上一答“申请人须为在册成员。”的出处',answer['answer'])
        self.assertIn('第2页',answer['answer'])
        client.generate.assert_not_called(); reviewer.generate.assert_not_called()

    def test_coverage_review_sees_uncited_retrieved_source(self):
        other={**self.chunk,'chunk_id':'b'*64,'text':'报名后须在线确认。'}
        client=Mock(model='qwen3.8-flash',provider='dashscope')
        client.generate.return_value=Generation(json.dumps(self.payload),100,40)
        reviewer=Mock();reviewer.generate.return_value=Generation(json.dumps(self.review),200,50)
        AtomicWebQA(client,reviewer).answer('申请条件','申请条件',[],{'context':[{'chunk':self.chunk},{'chunk':other}]})
        packet=json.loads(reviewer.generate.call_args.args[0][1]['content'])
        self.assertEqual(len(packet['sources']),2)
        self.assertEqual(packet['facts'][0]['citations'],[{'evidence_id':'E01'}])

    def test_empty_diagnostic_does_not_invalidate_boolean_decisions(self):
        review=deepcopy(self.review)
        for item in review['checks']+review['coverage']:item['reason']=''
        result,_,_=self.run_answer(review)
        self.assertEqual([f['fact_id'] for f in result['claims']],['F1'])

    def test_independent_inventory_can_detect_a_generator_omission(self):
        review=deepcopy(self.review)
        review['requirements']=[{'requirement_id':'C1','label':'成员资格','evidence_ids':['E01']},
                                {'requirement_id':'C2','label':'个人提交时间','evidence_ids':[]}]
        review['coverage']=[dict(requirement_id='C1',answered=True,recoverable=False,fact_ids=['F1'],reason='有据'),
                            dict(requirement_id='C2',answered=False,recoverable=False,fact_ids=[],reason='只知单位报送日')]
        result,_,_=self.run_answer(review)
        self.assertEqual(result['status'],'partial')
        self.assertIn('个人提交时间',result['missing_information'])

    def test_blind_planner_gets_sources_and_question_without_candidate_answer(self):
        payload=deepcopy(self.payload)
        payload['requirements']=[{'requirement_id':'P1','label':'模型缩窄的标签'}]
        payload['facts']=[{**payload['facts'][0],'requirement_ids':['P1']}]
        review=deepcopy(self.review)
        review['requirements']=[{'requirement_id':'P1','label':'原文规划主题','evidence_ids':['E01']}]
        review['checks']=review['checks'][:1]
        review['coverage'][0].update(requirement_id='P1',answered=True)
        review.pop('requirements')
        client=Mock(model='qwen3.8-flash',provider='dashscope')
        client.generate.return_value=Generation(json.dumps(payload),20,10)
        review['question_gaps']=[]
        for row in review['coverage']:row['applicable']=True
        reviewer=Mock();reviewer.generate.return_value=Generation(json.dumps(review_wire(review)),30,20)
        planner=Mock();planner.generate.return_value=Generation(json.dumps({'scope':'IN_SCOPE','source_plans':[
            {'evidence_id':'E01','requirements':['原文规划主题']}]}),10,10)
        result=AtomicWebQA(client,reviewer,planner=planner).answer('申请条件','申请条件',[],{'context':[{'chunk':self.chunk}]})
        packet=json.loads(planner.generate.call_args.args[0][1]['content'])
        self.assertEqual(set(packet),{'question','question_parts','evidence'})
        self.assertEqual(result['coverage_items'][0]['aspect'],'原文规划主题')
        self.assertEqual(result['usage']['generation_requests'],3)

    def test_planner_timeout_is_not_retried(self):
        planner=Mock();planner.generate.side_effect=GenerationError('timeout')
        client=Mock(model='qwen3.8-flash',provider='dashscope')
        result=AtomicWebQA(client,Mock(),planner=planner).answer('申请','申请',[],{'context':[{'chunk':self.chunk}]})
        planner.generate.assert_called_once();client.generate.assert_not_called()
        self.assertEqual(result['failure']['stage'],'coverage_planning')
        self.assertIsNone(result['usage']['input_tokens'])

    def test_source_plan_cannot_skip_a_retrieved_source_or_invent_an_id(self):
        for rows in ([],[{'evidence_id':'made-up','requirements':['主题']}],
                     [{'evidence_id':'E01','requirements':['主题']},{'evidence_id':'E01','requirements':['主题']} ]):
            with self.assertRaises(ValueError):source_plan_requirements({'source_plans':rows},{'E01':{}})

    def test_all_sources_irrelevant_is_not_a_planning_failure(self):
        self.assertEqual(source_plan_requirements({'source_plans':[{'evidence_id':'E01','requirements':[]}]},{'E01':{}}),[])

    def test_missing_question_label_must_be_an_exact_user_quote(self):
        from src.atomic_web_qa import question_gaps
        requirements=[]
        review={'question_gaps':[{'question_quote':'个人提交截止日','recoverable':False,'evidence_ids':[]},
            {'question_quote':'凭空编出的政策','recoverable':False,'evidence_ids':[]}]}
        gaps=question_gaps(review,'个人提交截止日是什么？',{},requirements)
        self.assertEqual(len(gaps),1)
        self.assertEqual(requirements,[{'requirement_id':'U1','label':'个人提交截止日'}])

    def test_optional_inventory_failure_keeps_original_evidence_qa_available(self):
        from src.source_inventory import InventoryGeneration
        review=deepcopy(self.review);review.pop('requirements');review['question_gaps']=[]
        for row in review['coverage']:row['applicable']=True
        client=Mock(model='qwen3.8-flash',provider='dashscope');client.generate.return_value=Generation(json.dumps(self.payload),100,40)
        reviewer=Mock();reviewer.generate.return_value=Generation(json.dumps(review_wire(review)),200,50)
        inventory=Mock();inventory.generate.side_effect=GenerationError('inventory_not_warmed',generation=InventoryGeneration('',0,0))
        result=AtomicWebQA(client,reviewer,source_inventory=inventory).answer('申请条件','申请条件',[],{'context':[{'chunk':self.chunk}]})
        self.assertEqual([f['fact_id'] for f in result['claims']],['F1'])
        self.assertEqual(result['source_inventory_status'],'unavailable')
        self.assertEqual(result['usage']['generation_requests'],2)
        inventory.generate.assert_called_once()

    def test_inventory_hints_are_not_sent_to_the_evidence_checker(self):
        from src.source_inventory import InventoryGeneration
        review=deepcopy(self.review);review.pop('requirements');review['question_gaps']=[]
        for row in review['coverage']:row['applicable']=True
        client=Mock(model='qwen3.8-flash',provider='dashscope');client.generate.return_value=Generation(json.dumps(self.payload),100,40)
        reviewer=Mock();reviewer.generate.return_value=Generation(json.dumps(review_wire(review)),200,50)
        inventory=Mock();inventory.generate.return_value=InventoryGeneration(json.dumps({'source_plans':[
            {'evidence_id':'E01','propositions':['错误导读：所有人都无需证明即可申请。']}]}),0,0)
        result=AtomicWebQA(client,reviewer,source_inventory=inventory).answer('申请条件','申请条件',[],{'context':[{'chunk':self.chunk}]})
        packet=json.loads(reviewer.generate.call_args.args[0][1]['content'])
        self.assertNotIn('source_inventory',packet)
        self.assertEqual(packet['sources'][0]['text'],self.chunk['text'])
        self.assertEqual([f['fact_id'] for f in result['claims']],['F1'])
        generation_packet=json.loads(client.generate.call_args.args[0][1]['content'])
        self.assertTrue(generation_packet['coverage_guides'][0]['unverified_navigation_only'])
        self.assertEqual(packet['coverage_targets'],generation_packet['coverage_guides'])
        self.assertEqual(result['usage']['generation_requests'],2)

    def test_source_inventory_and_independent_planner_can_run_together(self):
        from src.source_inventory import InventoryGeneration
        inventory = Mock()
        hints = {'source_plans': [{'evidence_id': 'E01', 'propositions': ['申请人须为在册成员。']}]}
        inventory.generate.return_value = InventoryGeneration(json.dumps(hints), 0, 0)
        planner = Mock()
        planner.generate.return_value = Generation(json.dumps({'scope': 'IN_SCOPE', 'item_checks': [
            {'item_id': 'E01.I1', 'include': True, 'label': '申请资格'}]}), 50, 10)
        payload = deepcopy(self.payload)
        payload['facts'] = [payload['facts'][0]]
        payload['facts'][0]['requirement_ids'] = ['S1']
        client = Mock(model='qwen3.8-flash', provider='dashscope')
        client.generate.return_value = Generation(json.dumps(payload), 100, 40)
        review = {'checks': [self.review['checks'][0]], 'coverage': [
            {'requirement_id': 'S1', 'applicable': True, 'answered': True, 'recoverable': False, 'fact_ids': ['F1'], 'reason': ''}],
            'question_gaps': []}
        reviewer = Mock()
        reviewer.generate.return_value = Generation(json.dumps(review_wire(review)), 200, 50)
        result = AtomicWebQA(client, reviewer, planner=planner, source_inventory=inventory).answer(
            '申请资格？', '申请资格？', [], {'context': [{'chunk': self.chunk}]})
        plan_input = json.loads(planner.generate.call_args.args[0][1]['content'])
        self.assertEqual(plan_input['items'][0]['source_hint'], hints['source_plans'][0]['propositions'][0])
        self.assertNotIn('facts', plan_input)
        answer_input = json.loads(client.generate.call_args.args[0][1]['content'])
        self.assertEqual(answer_input['coverage_plan'], [{'requirement_id': 'S1', 'label': '申请中与问题相关的规定'}])
        check_input = json.loads(reviewer.generate.call_args.args[0][1]['content'])
        self.assertNotIn('source_inventory', check_input)
        self.assertEqual(result['usage']['generation_requests'], 3)
        self.assertEqual(result['coverage_items'][0]['status'], 'supported')

    def test_recoverable_gap_has_at_most_one_supplement(self):
        first=deepcopy(self.review); first['coverage'][0]['recoverable']=True
        extra=deepcopy(self.payload); extra['facts']=[extra['facts'][0]]
        extra['facts'][0]['fact_id']='F3';extra['facts'][0]['text']='各单位于10月8日报送。'
        final=deepcopy(first)
        final['checks']=[final['checks'][0],{**final['checks'][0],'fact_id':'R_F3'}]
        final['coverage'][0]['fact_ids']=['F1','R_F3']
        client=Mock(model='qwen3.8-flash',provider='dashscope')
        client.generate.side_effect=[Generation(json.dumps(self.payload),10,10),Generation(json.dumps(extra),10,10)]
        reviewer=Mock();reviewer.generate.side_effect=[Generation(json.dumps(first),10,10),Generation(json.dumps(final),10,10)]
        result=AtomicWebQA(client,reviewer).answer('申请','申请',[],{'context':[{'chunk':self.chunk}]})
        self.assertEqual(len(result['claims']),2)
        self.assertEqual(result['usage']['generation_requests'],4)
        self.assertEqual(result['coverage_supplement']['maximum_rounds'],1)
        self.assertEqual(client.generate.call_count,2);self.assertEqual(reviewer.generate.call_count,2)

    def test_supplement_timeout_keeps_first_verified_facts(self):
        first=deepcopy(self.review);first['coverage'][0]['recoverable']=True
        client=Mock(model='qwen3.8-flash',provider='dashscope')
        client.generate.side_effect=[Generation(json.dumps(self.payload),10,10),GenerationError('timeout')]
        reviewer=Mock();reviewer.generate.return_value=Generation(json.dumps(first),10,10)
        result=AtomicWebQA(client,reviewer).answer('申请','申请',[],{'context':[{'chunk':self.chunk}]})
        self.assertTrue(result['displayable'])
        self.assertEqual([f['fact_id'] for f in result['claims']],['F1'])
        self.assertEqual(result['coverage_supplement']['failure'],'timeout')
        self.assertEqual(client.generate.call_count,2)
        self.assertIsNone(result['usage']['input_tokens'])
        self.assertIsNone(result['usage']['output_tokens'])
