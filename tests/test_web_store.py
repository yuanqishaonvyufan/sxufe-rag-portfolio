"""Network-free persistence and dependency compatibility regressions."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.replay_environment import replay_inputs_match
from src.web_rag import contextual_question
from src.web_store import ConversationStore, RequestConflict


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = ConversationStore(Path(self.temp.name) / "sessions.sqlite")
        self.sid = self.store.create()["id"]

    def tearDown(self):
        self.temp.cleanup()

    def test_idempotent_completed_request(self):
        self.store.reserve(self.sid, "request-one", "实习")
        result = {"answer": "test", "citations": []}
        self.store.finish("request-one", result)
        self.assertEqual(self.store.reserve(self.sid, "request-one", "实习"), result)

    def test_pending_and_failed_are_never_resent(self):
        self.store.reserve(self.sid, "r1", "实习")
        with self.assertRaises(RequestConflict):
            self.store.reserve(self.sid, "r1", "实习")
        with self.assertRaises(RequestConflict):
            self.store.reserve(self.sid, "r2", "新问题")
        self.store.finish("r1", error="unknown")
        with self.assertRaises(RequestConflict):
            self.store.reserve(self.sid, "r1", "实习")

    def test_restore_in_new_store_instance(self):
        self.store.reserve(self.sid, "r1", "题目")
        self.store.finish("r1", {"answer": "答"})
        restored = ConversationStore(self.store.path)
        self.assertEqual(restored.get(self.sid)["messages"][0]["result"]["answer"], "答")

    def test_interrupted_session_recovers_without_second_send(self):
        self.store.reserve(self.sid, "r1", "处理中")
        restored = ConversationStore(self.store.path)
        self.assertEqual(restored.recover_interrupted(), 1)
        self.assertEqual(restored.get(self.sid)["messages"][0]["state"], "failed")
        with self.assertRaises(RequestConflict):
            restored.reserve(self.sid, "r1", "处理中")
        self.assertEqual(restored.recover_interrupted(), 0)

    def test_user_turn_only_followup(self):
        messages = [{"state": "complete", "question": "专业实习需要多久", "result": {"answer": "not evidence"}}]
        self.assertIn("专业实习", contextual_question("那要交什么", messages))
        self.assertNotIn("not evidence", contextual_question("那要交什么", messages))
        self.assertEqual(contextual_question("申请求职补贴", messages), "申请求职补贴")

    def test_session_separation(self):
        other = self.store.create()["id"]
        self.store.reserve(self.sid, "r1", "题目")
        self.assertEqual(self.store.get(other)["messages"], [])

    def test_elliptical_detail_questions_keep_the_explicit_topic(self):
        previous = [{"state": "complete", "question": "研究生毕业需要什么条件简要回答",
                     "result": {"scope_status": "IN_SCOPE"}}]
        for question in ("具体有啥？", "条件具体是啥", "详细说说", "能展开讲一下吗"):
            with self.subTest(question=question):
                query = contextual_question(question, previous)
                self.assertIn("研究生毕业", query)
                self.assertIn(question, query)

    def test_uncertain_and_wrong_topic_answers_do_not_replace_user_antecedent(self):
        previous = [
            {"state": "complete", "question": "研究生毕业需要什么条件简要回答", "result": {}},
            {"state": "complete", "question": "具体有啥？", "result": {"scope_status": "UNCERTAIN"}},
            {"state": "complete", "question": "条件具体是啥", "result": {"answer": "求职补贴申请资格"}},
        ]
        query = contextual_question("具体有啥？", previous)
        self.assertIn("研究生毕业", query)
        self.assertNotIn("求职补贴", query)

    def test_explicit_new_topic_is_not_rewritten(self):
        previous = [{"state": "complete", "question": "毕业条件", "result": {}}]
        question = "求职补贴如何申请？"
        self.assertEqual(contextual_question(question, previous), question)
        self.assertEqual(contextual_question("具体有啥？", []), "具体有啥？")

    def test_missing_session_never_reserves(self):
        with self.assertRaises(KeyError):
            self.store.reserve("missing", "r1", "题目")


class ReplayEnvironmentTests(unittest.TestCase):
    def test_additive_runtime_manifest_drift(self):
        current = {"uv.lock": "new", "pyproject.toml": "new", "gold": "same"}
        old = {"uv.lock": "old", "pyproject.toml": "old", "gold": "same"}
        self.assertTrue(replay_inputs_match(current, old))

    def test_data_drift_or_changed_sdk_rejected(self):
        self.assertFalse(replay_inputs_match({"gold": "new"}, {"gold": "old"}))
        with patch("src.replay_environment.version", return_value="different"):
            self.assertFalse(replay_inputs_match({"uv.lock": "new"}, {"uv.lock": "old"}))
