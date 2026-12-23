"""Additional-information scope and exact de-duplication, using synthetic data."""
from unittest import TestCase
from src.web_followup_display import limit_additional_context, show_additional_information
from src.qa_display import build_display_response
from src.web_conversation import conversation_turns

class AdditionalInformationTests(TestCase):
    def test_more_stays_in_previous_source_chapter(self):
        context={"E1":{"source_file":"a.pdf","chapter":"论文","section":"一"},
                 "E2":{"source_file":"a.pdf","chapter":"入学","section":"二"},
                 "E3":{"source_file":"b.pdf","chapter":"论文","section":"一"}}
        history=[{"source_scopes":[{"source_file":"a.pdf","chapter":"论文","section":"三"}]}]
        self.assertEqual(list(limit_additional_context(context,history)),["E1"])

    def test_section_fallback_and_missing_scope_do_not_create_false_match(self):
        context={"E1":{"source_file":"a.pdf","section":"一"},"E2":{"source_file":"a.pdf","section":"二"}}
        history=[{"source_scopes":[{"source_file":"a.pdf","chapter":None,"section":"一"}]}]
        self.assertEqual(list(limit_additional_context(context,history)),["E1"])
        self.assertEqual(limit_additional_context(context,[]),context)

    def test_no_new_facts_returns_explicit_boundary_without_fake_citations(self):
        result=build_display_response()
        result["claims"]=[];result["citations"]=[];result["status"]="insufficient"
        response=show_additional_information(result,[])
        self.assertIn("没有找到",response["answer"])
        self.assertEqual(response["citations"],[])

    def test_bounded_history_keeps_source_scope_without_unverified_answer(self):
        m={"state":"complete","question":"前提","result":{"claims":[],"citations":[
            {"source_file":"a.pdf","chapter":"论文","section":"一"}]}}
        self.assertEqual(conversation_turns([m])[0]["source_scopes"][0]["chapter"],"论文")
