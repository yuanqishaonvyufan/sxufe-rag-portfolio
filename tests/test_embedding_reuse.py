from unittest import TestCase
from unittest.mock import Mock

from src.embedding_reuse import assemble_vectors, embedding_input


class EmbeddingReuseTests(TestCase):
    def test_only_changed_inputs_are_embedded_and_original_order_is_retained(self):
        chunks = [{'text': text} for text in ['unchanged', 'new', 'unchanged', 'new']]
        embed = Mock(return_value=[[0, 1]])
        vectors, report = assemble_vectors(chunks, {'unchanged': [1, 0]}, embed)
        embed.assert_called_once_with(['new'])
        self.assertEqual(vectors, [[1, 0], [0, 1], [1, 0], [0, 1]])
        self.assertEqual(report, {'reused_chunks': 2, 'embedded_chunks': 2, 'unique_embedding_inputs': 1})

    def test_metadata_not_in_embedding_input_does_not_force_a_new_request(self):
        chunk = {'text': 'same source', 'document_title': 'title', 'version_status': 'unknown'}
        changed = {**chunk, 'version_status': 'verified'}
        embed = Mock()
        vectors, report = assemble_vectors([changed], {embedding_input(chunk): [1, 0]}, embed)
        embed.assert_not_called()
        self.assertEqual(report['reused_chunks'], 1)
        self.assertEqual(vectors, [[1, 0]])

    def test_title_or_policy_version_change_is_a_changed_embedding_input(self):
        old = {'text': 'same text', 'document_title': 'title', 'policy_version': '2020'}
        new = {**old, 'policy_version': '2025'}
        embed = Mock(return_value=[[0, 1]])
        _, report = assemble_vectors([new], {embedding_input(old): [1, 0]}, embed)
        embed.assert_called_once_with([embedding_input(new)])
        self.assertEqual(report['embedded_chunks'], 1)

    def test_normalization_is_exact_nfc_and_strip_not_semantic_similarity(self):
        embed = Mock()
        _, report = assemble_vectors([{'text': '  e\u0301  '}], {'é': [1, 0]}, embed)
        embed.assert_not_called()
        self.assertEqual(report['reused_chunks'], 1)

    def test_partial_provider_response_is_not_silently_accepted(self):
        with self.assertRaises(ValueError):
            assemble_vectors([{'text': 'one'}, {'text': 'two'}], {}, Mock(return_value=[[1, 0]]))
