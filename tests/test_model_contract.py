from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import TestCase

from src.citation_validator import AnswerFormatError
from src.generation_config import ATOMIC_REVIEW_PROFILE
from src.llm_client import response_format
from src.model_contract import active_schema, generation_schema, review_schema, validate_contract as validate_shape


class ModelContractTests(TestCase):
    def packet(self, size=1):
        return {'facts': [{'fact_id': 'F' + str(i)} for i in range(size)],
                'requirements': [{'requirement_id': 'Q1'}], 'sources': [{'evidence_id': 'E01'}],
                'coverage_targets': [{'requirement_id': 'Q1', 'parts': ['甲', '乙']}]}

    def test_bounds_never_force_a_truth_verdict(self):
        schema = review_schema('entailment', self.packet())
        for verdict in ('supported', 'unsupported', 'contradicted', 'condition_mismatch'):
            validate_shape({'checks': [{'fact_id': 'F0', 'verdict': verdict, 'relevant': True}],
                            'coverage': [], 'question_gaps': []}, schema)
        with self.assertRaises(AnswerFormatError):
            validate_shape({'checks': [], 'coverage': [], 'question_gaps': []}, schema)

    def test_coverage_cannot_grow_arrays_or_override_truth(self):
        schema = review_schema('coverage', self.packet())
        payload = {'checks': [], 'coverage': [{'requirement_id': 'Q1', 'status': 'not_applicable',
            'reason': '与问题无关。', 'fact_ids': [], 'part_statuses': []}], 'question_gaps': []}
        validate_shape(payload, schema)
        payload['coverage'][0]['part_statuses'] = [0] * 100
        with self.assertRaises(AnswerFormatError): validate_shape(payload, schema)

    def test_schema_is_request_local_and_resets_after_failure(self):
        barrier = Barrier(2)
        def run(size):
            schema = review_schema('entailment', self.packet(size))
            with generation_schema(schema):
                barrier.wait(timeout=3)
                return response_format(ATOMIC_REVIEW_PROFILE)['json_schema']['schema']['properties']['checks']['maxItems']
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(run, [1, 3])), [1, 3])
        with self.assertRaises(RuntimeError):
            with generation_schema({'temporary': True}): raise RuntimeError('failure')
        self.assertIsNone(active_schema.get())
