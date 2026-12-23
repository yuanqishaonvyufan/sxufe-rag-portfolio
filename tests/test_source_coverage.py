from unittest import TestCase
from src.citation_validator import AnswerFormatError
from src.source_coverage import coverage_items, selected_requirements


class SourceCoverageTests(TestCase):
    def test_compression_retains_all_hints_and_small_document_siblings(self):
        from src.source_coverage import complete_source_guides
        context={'E01':{'source_file':'甲.pdf','section':'分项甲','section_path':['总项','分项甲'],'text':'原文甲'},
                 'E02':{'source_file':'甲.pdf','section':'分项乙','section_path':['总项','分项乙'],'text':'原文乙'},
                 'E03':{'source_file':'乙.pdf','section':'分项乙','section_path':['总项','分项乙'],'text':'无关原文'}}
        inventory={'source_plans':[{'evidence_id':'E01','propositions':['被选要点','未被选但同段的条件']} ]}
        requirements,guides=complete_source_guides(context,inventory,[],[{'evidence_id':'E01'}])
        self.assertEqual([g['evidence_id'] for g in guides],['E01','E01','E02'])
        self.assertIn('未被选但同段的条件',guides[1]['source_hint'])
        self.assertNotIn('未被选但同段的条件',requirements[0]['label'])
    def test_focus_filters_whole_original_chunks_and_retains_fallback(self):
        from src.source_coverage import focused_sources
        sources=[{'evidence_id':'E01','text':'正文和否定条件'}, {'evidence_id':'E02','text':'另一个主题'}]
        self.assertEqual(focused_sources(sources,[{'evidence_id':'E01'}]),[sources[0]])
        self.assertEqual(focused_sources(sources,[]),sources)

    def test_large_chapter_siblings_do_not_expand_a_specific_section_query(self):
        from src.source_coverage import complete_source_guides
        context={f'E{i:02d}':{'source_file':'甲.pdf','section':f'第{i}节',
                             'section_path':['大章',f'第{i}节'],'text':f'第{i}节正文'} for i in range(1,8)}
        _,guides=complete_source_guides(context,None,[],[{'evidence_id':'E01'}])
        self.assertEqual([g['evidence_id'] for g in guides],['E01'])
    def test_missing_or_duplicate_items_cannot_silently_complete_a_plan(self):
        items = [{'item_id': 'E01.I1'}, {'item_id': 'E01.I2'}]
        row = {'item_id': 'E01.I1', 'include': True, 'label': '条件'}
        for checks in ([row], [row, row]):
            with self.assertRaises(AnswerFormatError):
                selected_requirements({'item_checks': checks}, items)

    def test_cache_miss_uses_original_source_and_keeps_selected_source_identity(self):
        context = {'E03': {'text': '原文第一句。第二句。'}}
        items = coverage_items(context, None)
        requirements, guides = selected_requirements({'item_checks': [
            {'item_id': 'E03.I1', 'include': True, 'label': '办理要求'}]}, items)
        self.assertEqual(requirements, [{'requirement_id': 'P1', 'label': '办理要求'}])
        self.assertEqual(guides[0]['evidence_id'], 'E03')
        self.assertEqual(guides[0]['source_hint'], context['E03']['text'])

    def test_independent_plan_is_minimum_coverage_and_cannot_be_relabelled(self):
        from src.atomic_web_qa import merge_requirements
        planned = [{'requirement_id': 'P1', 'label': '原清单条件'}]
        generated = [{'requirement_id': 'P1', 'label': '偷偷缩小条件'},
                     {'requirement_id': 'Q1', 'label': '另一个有据的相关部分'}]
        self.assertEqual(merge_requirements(planned, generated), planned + [generated[1]])
