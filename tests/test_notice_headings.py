"""Notice headings can contain facts and must retain source binding."""
from unittest import TestCase

from src.context_builder import evidence_record
from src.web_answer_options import answer_options
from src.generated_web_qa import paragraph_errors


class NoticeHeadingTests(TestCase):
    def test_date_and_place_in_a_heading_are_kept_as_source_facts(self):
        heading = "2.现场登记：2026 年 9 月 13 日，活动中心 3 层 303 教室。"
        chunk = {"source_file": "合成通知.pdf", "chunk_id": "a" * 64, "pdf_pages": [1],
                 "section_id": "school_notice:2", "section": heading, "chapter": heading,
                 "text": heading + "\n请按通知安排参加。"}
        source = evidence_record(chunk, "E01")
        context = {"E01": source}
        facts = answer_options(context, "什么时候、在哪里登记？")
        exact = next(row for row in facts.values() if "303教室" in row["text"])
        self.assertIn("2026年9月13日", exact["text"])
        self.assertEqual(exact["citations"][0]["quote"], chunk["text"])
        self.assertEqual(paragraph_errors("登记时间为2026年9月13日，地点在活动中心三层303教室。", [exact], context), [])
        self.assertIn("numeric_support_mismatch", paragraph_errors("登记在2027年9月13日。", [exact], context))
