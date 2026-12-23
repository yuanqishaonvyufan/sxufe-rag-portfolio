import json
from unittest import TestCase
from unittest.mock import patch
from requests import Response
from src.atomic_schema import VERSION, PLANNED_REVIEW_VERSION
from src.llm_client import make_generation_client


class ThinkingProfileTests(TestCase):
    def test_bounded_thinking_is_explicit_and_provider_usage_is_not_discounted(self):
        response = Response()
        response.status_code = 200
        response._content = json.dumps({'output': {'choices': [{'finish_reason': 'stop', 'message': {
            'role': 'assistant', 'content': [{'text': '{}'}]}}]},
            'usage': {'input_tokens': 100, 'output_tokens': 1750}}).encode()
        for version, budget in ((VERSION, 1024), (PLANNED_REVIEW_VERSION, 0)):
            with self.subTest(version=version), patch('requests.Session') as factory:
                post = factory.return_value.__enter__.return_value.post
                post.return_value = response
                client = make_generation_client('fixture', approved=True, schema_version=version,
                                                thinking_budget=budget)
                result = client.generate([{'role': 'user', 'content': '测试JSON'}])
                parameters = json.loads(post.call_args.kwargs['data'])['parameters']
                self.assertEqual(parameters['enable_thinking'], budget > 0)
                self.assertEqual(parameters.get('thinking_budget', 0), budget)
                self.assertTrue(parameters['response_format']['json_schema']['strict'])
                self.assertEqual(result.output_tokens, 1750)
                post.assert_called_once()

    def test_invalid_thinking_budget_is_rejected_before_sending(self):
        for budget in (-1, 2049, True, 0.5):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                make_generation_client('fixture', thinking_budget=budget)
