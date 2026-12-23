"""General safety regressions, with no user-specific IDs or answer whitelist."""
from unittest import TestCase
from unittest.mock import patch
from src.generated_web_qa import paragraph_candidates,paragraph_errors
class GeneratedSafetyTests(TestCase):
    def test_failed_amount_does_not_leave_a_dangling_this_standard(self):
        options={1:{"text":"可靠事实","citations":[]}}
        with patch("src.generated_web_qa.paragraph_errors",side_effect=lambda t,*_: ["numeric_support_mismatch"] if "5000" in t else []):
            candidates,rejected=paragraph_candidates([{"text":"每人5000元。这一标准源于有关规定。","fact_ids":[1]}],options,{})
        self.assertEqual(candidates,[])
        self.assertIn("orphaned_reference",rejected[-1]["reasons"])
    def test_independent_correct_sentence_survives_an_incorrect_one(self):
        options={1:{"text":"可靠事实","citations":[]}}
        with patch("src.generated_web_qa.paragraph_errors",side_effect=lambda t,*_: ["numeric_support_mismatch"] if "5000" in t else []):
            candidates,_=paragraph_candidates([{"text":"金额5000元。独立正确句。","fact_ids":[1]}],options,{})
        self.assertEqual(candidates[0]["text"],"独立正确句。")
    def test_a_local_model_review_is_not_an_array_boolean(self):
        from src.generated_web_qa import checked_reviews
        from src.citation_validator import AnswerFormatError
        with self.assertRaises(AnswerFormatError):
            checked_reviews('{"reviews":[true]}', ("P01",))
