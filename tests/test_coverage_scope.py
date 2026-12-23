import json
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

from src.atomic_web_qa import AtomicWebQA, messages_for
from src.coverage_scope import source_parts, freeze_scope, fixed_coverage
from src.llm_client import Generation, GenerationError
from tests.test_atomic_web_qa import sample_chunk


def generation(payload):
    return Generation(json.dumps(payload, ensure_ascii=False), 100, 20)


def truth(identifiers):
    return generation({'checks': [{'fact_id': fid, 'verdict': 'supported', 'relevant': True} for fid in identifiers],
                       'coverage': [], 'question_gaps': []})


def coverage(codes, identifiers):
    return generation({'coverage': {'S1': {
        'part_checks': {'P' + str(i): {'status': code, 'fact_ids': facts, 'evidence_ids': ['E01']}
                        for i, (code, facts) in enumerate(zip(codes, identifiers), 1)}}}, 'question_gaps': []})


class FrozenScopeTests(TestCase):
    def setUp(self):
        self.scope = generation({'scope': 'IN_SCOPE', 'answer_mode': 'overview', 'source_checks': {'E01': {
            'unit_role': 'primary', 'start_part': 'P1', 'end_part': 'P2',
            'parts': {'P1': 'answer', 'P2': 'context'}}}})
        self.initial = {'scope': 'IN_SCOPE', 'requirements': [{'requirement_id': 'S1', 'label': '申请要求'}],
            'facts': [{'fact_id': 'F1', 'text': '申请人须为在册成员。', 'requirement_ids': ['S1'], 'evidence': [{'evidence_id': 'E01'}]}]}

    def test_scope_runs_blind_then_supplement_keeps_exact_same_targets(self):
        extra = deepcopy(self.initial)
        extra['facts'] = [{'fact_id': 'F2', 'text': '各单位于10月8日报送。',
                           'requirement_ids': ['S1'], 'evidence': [{'evidence_id': 'E01'}]}]
        client = Mock(model='fixture', provider='fixture')
        client.generate.side_effect = [generation(self.initial), generation(extra)]
        reviewer = Mock()
        reviewer.generate.side_effect = [self.scope, truth(['F1']), coverage([1, 0], [['F1'], []]),
                                         truth(['F1', 'R_F2']), coverage([1, 1], [['F1'], ['R_F2']])]
        traces = []
        result = AtomicWebQA(client, reviewer, scope_first=True, separate_review=True, trace=traces.append).answer(
            '申请资格及报送要求是什么？', '申请资格及报送要求是什么？', [], {'context': [{'chunk': sample_chunk()}]})
        self.assertEqual(len(result['claims']), 2)
        self.assertEqual(result['usage']['generation_requests'], 7)
        self.assertTrue(result['coverage_supplement']['attempted'])
        scope_packet = json.loads(reviewer.generate.call_args_list[0].args[0][1]['content'])
        self.assertNotIn('facts', scope_packet)
        self.assertEqual(scope_packet['sources'][0]['text'], sample_chunk()['text'])
        records = traces[0]['separate_review_records']
        packets = [json.loads(record['messages'][1]['content']) for record in records if record['stage'] == 'coverage']
        self.assertEqual(packets[0]['coverage_targets'], packets[1]['coverage_targets'])
        self.assertTrue(all('question' not in json.loads(record['messages'][1]['content']) for record in records if record['stage'] == 'entailment'))

    def test_scope_unknown_stops_without_answer_generation(self):
        client = Mock(model='fixture', provider='fixture')
        reviewer = Mock(generate=Mock(side_effect=GenerationError('timeout')))
        result = AtomicWebQA(client, reviewer, scope_first=True, separate_review=True).answer(
            '办理要求？', '办理要求？', [], {'context': [{'chunk': sample_chunk()}]})
        self.assertEqual(result['failure']['stage'], 'coverage_scope')
        client.generate.assert_not_called()
        self.assertEqual(reviewer.generate.call_count, 1)

    def test_fixed_review_cannot_reclassify_selected_clause_as_irrelevant(self):
        packet = {'requirements': [{'requirement_id': 'S1', 'label': '办理要求'}],
            'coverage_targets': [{'requirement_id': 'S1', 'evidence_id': 'E01', 'parts': ['第一项']}],
            'facts': [{'fact_id': 'F1', 'citations': [{'evidence_id': 'E01'}]}],
            'sources': [{'evidence_id': 'E01', 'text': '第一项'}], 'question': '办理要求？'}
        checked = [{'fact_id': 'F1', 'entailed': True}]
        review, error = fixed_coverage(packet, Mock(return_value=coverage([2], [[]])), messages_for, [], checked)
        self.assertIsNotNone(error)
        self.assertEqual(review['checks'], checked)
        self.assertFalse(review['coverage'][0]['answered'])

    def test_complete_clause_requires_a_fact_citing_its_frozen_source(self):
        packet = {'requirements': [{'requirement_id': 'S1', 'label': '办理要求'}],
            'coverage_targets': [{'requirement_id': 'S1', 'evidence_id': 'E01', 'parts': ['第一项']}],
            'facts': [{'fact_id': 'F1', 'citations': [{'evidence_id': 'E02'}]}],
            'sources': [{'evidence_id': 'E01', 'text': '第一项'}, {'evidence_id': 'E02', 'text': '另一文件'}]}
        review, error = fixed_coverage(packet, Mock(return_value=coverage([1], [['F1']])), messages_for, [], [])
        self.assertIsNone(error)
        self.assertFalse(review['coverage'][0]['answered'])
        self.assertEqual(review['coverage_validation_failures'], ['S1'])

    def test_large_source_is_grouped_without_dropping_original_text(self):
        text = ''.join(f'条件{i}。' for i in range(1000))
        rows = source_parts([{'evidence_id': 'E01', 'text': text}])
        self.assertLessEqual(len(rows[0]['parts']), 240)
        self.assertEqual(''.join(rows[0]['parts']), text)

    def test_related_actions_can_be_selected_separately_for_a_narrow_question(self):
        text = '受理人登记材料，三个工作日内答复。'
        rows = source_parts([{'evidence_id': 'E01', 'text': text}])
        self.assertEqual(rows[0]['parts'], ['受理人登记材料，', '三个工作日内答复。'])
        self.assertEqual(''.join(rows[0]['parts']), text)

    def test_context_is_preserved_in_parent_but_not_added_to_answer_obligations(self):
        sources = [{'evidence_id': 'E01', 'text': '表格字段。办理条件。办理要求。', 'section': '说明'}]
        call = Mock(return_value=generation({'scope': 'IN_SCOPE', 'answer_mode': 'focused', 'source_checks': {'E01': {
            'unit_role': 'primary', 'start_part': 'P1', 'end_part': 'P3',
            'parts': {'P1': 'context', 'P2': 'condition', 'P3': 'answer'}}}}))
        record = {}
        requirements, guides = freeze_scope('办理要求？', sources, call, messages_for, record)
        self.assertEqual(guides[0]['parts'], ['办理要求。'])
        packet = json.loads(call.call_args.args[0][1]['content'])
        self.assertEqual(packet['sources'][0]['text'], sources[0]['text'])
        requirements.append({'requirement_id': 'later', 'label': '后续问题'})
        self.assertEqual(len(record['requirements']), 1)

    def test_focused_answer_uses_relevant_facts_without_relabeling_other_facts_false(self):
        scope = generation({'scope': 'IN_SCOPE', 'answer_mode': 'focused', 'source_checks': {'E01': {
            'unit_role': 'primary', 'start_part': 'P1', 'end_part': 'P2',
            'parts': {'P1': 'answer', 'P2': 'context'}}}})
        payload = deepcopy(self.initial)
        payload['facts'].append({'fact_id': 'F2', 'text': '各单位于10月8日报送。',
                                'requirement_ids': ['S1'], 'evidence': [{'evidence_id': 'E01'}]})
        client = Mock(model='fixture', provider='fixture', generate=Mock(return_value=generation(payload)))
        reviewer = Mock(generate=Mock(side_effect=[scope, truth(['F1', 'F2']), coverage([1], [['F1']])]))
        result = AtomicWebQA(client, reviewer, scope_first=True, separate_review=True).answer(
            '申请资格是什么？只回答资格。', '申请资格是什么？只回答资格。', [], {'context': [{'chunk': sample_chunk()}]})
        self.assertEqual([fact['fact_id'] for fact in result['claims']], ['F1'])
        self.assertEqual(result['answer_scope_filtered'], ['F2'])
        self.assertEqual(result['validation_summary']['rejected'], 0)

    def test_each_selected_key_is_required_and_extra_keys_are_rejected(self):
        packet = {'requirements': [{'requirement_id': 'S1', 'label': '办理要求'}],
            'coverage_targets': [{'requirement_id': 'S1', 'evidence_id': 'E01', 'parts': ['第一项']}],
            'facts': [{'fact_id': 'F1', 'citations': [{'evidence_id': 'E01'}]}],
            'sources': [{'evidence_id': 'E01', 'text': '第一项'}]}
        bad = json.loads(coverage([1], [['F1']]).content)
        bad['coverage']['S1']['part_checks']['extra'] = bad['coverage']['S1']['part_checks']['P1']
        review, error = fixed_coverage(packet, Mock(return_value=generation(bad)), messages_for, [], [])
        self.assertIsNotNone(error)
        self.assertFalse(review['coverage'][0]['answered'])

    def test_unrelated_sources_can_use_empty_unit_boundaries(self):
        sources = [{'evidence_id': 'E01', 'text': '所问要求。', 'section': '说明'},
                   {'evidence_id': 'E02', 'text': '另一事项。', 'section': '其他'}]
        payload = {'scope': 'IN_SCOPE', 'answer_mode': 'overview', 'source_checks': {
            'E01': {'unit_role': 'primary', 'start_part': 'P1', 'end_part': 'P1', 'parts': {'P1': 'answer'}},
            'E02': {'unit_role': 'unrelated', 'start_part': '', 'end_part': '', 'parts': {'P1': 'unrelated'}}}}
        _, guides = freeze_scope('所问要求？', sources, Mock(return_value=generation(payload)), messages_for, {})
        self.assertEqual([row['evidence_id'] for row in guides], ['E01'])
class FrozenProofRetentionTests(TestCase):
    def test_only_proof_inside_same_frozen_source_is_retained(self):
        from src.coverage_scope import support_inside_scope
        targets=[{'evidence_id':'E01','parts':['整体办理时长 12 天。']}]
        def check(eid,text):return {'source_support':[{'evidence_id':eid,'quote':text}]}
        self.assertTrue(support_inside_scope(check('E01','整体办理时长 12 天。'),targets))
        self.assertFalse(support_inside_scope(check('E02','整体办理时长 12 天。'),targets))
        self.assertFalse(support_inside_scope(check('E01','负责人签字后归档。'),targets))
