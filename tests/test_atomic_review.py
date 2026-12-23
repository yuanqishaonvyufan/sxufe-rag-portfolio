from unittest import TestCase
from src.atomic_review import decode_review,bind_coverage_sources
from src.atomic_web_qa import approved_facts


class CompactReviewTests(TestCase):
    def test_complete_coverage_must_cite_its_target_source(self):
        row={'requirement_id':'S1','answered':True,'recoverable':False,'fact_ids':['F1']}
        review={'coverage':[row]}
        guides=[{'requirement_id':'S1','evidence_id':'E02'}]
        fact={'fact_id':'F1','citations':[{'evidence_id':'E01'}]}
        bound=bind_coverage_sources(review,guides,[fact])['coverage'][0]
        self.assertFalse(bound['answered']);self.assertTrue(bound['recoverable'])
        self.assertTrue(row['answered'])
        fact['citations'].append({'evidence_id':'E02'})
        self.assertTrue(bind_coverage_sources(review,guides,[fact])['coverage'][0]['answered'])

    def test_question_parts_preserve_all_literal_user_clauses(self):
        import json
        from src.atomic_web_qa import messages_for
        question='甲事项由谁负责，乙事项有哪些条件？'
        packet=json.loads(messages_for('system_prompt_web_atomic_v1.md',{'question':question})[1]['content'])
        self.assertEqual(packet['question'],question)
        self.assertEqual(packet['question_parts'],['甲事项由谁负责','乙事项有哪些条件'])

    def test_repair_receives_exact_missing_clause_and_bound_source(self):
        review={'coverage':[{'requirement_id':'S1','answered':False,'recoverable':True,
                             'fact_ids':['F1'],'part_statuses':[1,0],'reason':'概括理由说已回答'}]}
        guides=[{'requirement_id':'S1','evidence_id':'E07','parts':['已答的条件','待补的后续动作']}]
        row=bind_coverage_sources(review,guides,[])['coverage'][0]
        self.assertEqual(row['missing_parts'],['待补的后续动作'])
        self.assertEqual(row['evidence_ids'],['E07'])
        self.assertNotEqual(row['reason'],review['coverage'][0]['reason'])

    def test_compact_negative_decisions_cannot_approve_a_fact(self):
        wire={'checks':[{'fact_id':str(i),'verdict':verdict,'relevant':True}
                        for i,verdict in enumerate(('supported','unsupported','contradicted','condition_mismatch'))],
              'coverage':[],'question_gaps':[]}
        facts=[{'fact_id':str(i),'requirement_ids':['Q1'],'citations':[]} for i in range(4)]
        accepted,decisions=approved_facts(facts,decode_review(wire))
        self.assertEqual([f['fact_id'] for f in accepted],['0'])
        self.assertEqual([d['validation_status'] for d in decisions],
                         ['supported','unsupported','unsupported','unsupported'])

    def test_recoverable_and_unavailable_gaps_remain_distinct(self):
        wire={'checks':[],'question_gaps':[],'coverage':[
            {'requirement_id':str(i),'status':status,'fact_ids':[]} for i,status in enumerate(
                ('complete','needs_supplement','unavailable','not_applicable'))]}
        decoded=decode_review(wire)['coverage']
        self.assertEqual([r['recoverable'] for r in decoded],[False,True,False,False])
        self.assertEqual([r['answered'] for r in decoded],[True,False,False,False])
        self.assertFalse(decoded[-1]['applicable'])
