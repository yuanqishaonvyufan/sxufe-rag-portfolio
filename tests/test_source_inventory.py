import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from src.llm_client import Generation,GenerationError
from src.source_inventory import SourceInventoryClient


def messages(eid='E01',text='申请人须为在册成员。'):
    return [{'role':'system','content':'source-only rules'}, {'role':'user','content':json.dumps({'evidence':[
        {'evidence_id':eid,'chunk_id':'a'*64,'text':text,'source_file':'fixture.pdf','pdf_pages':[1]}]})}]


class SourceInventoryTests(TestCase):
    def test_cache_is_question_independent_and_rebinds_current_evidence_id(self):
        with TemporaryDirectory() as temp:
            producer=Mock(model='qwen3.8-flash');producer.generate.return_value=Generation(json.dumps({'source_plans':[
                {'evidence_id':'E01','propositions':['申请人须为在册成员。']}]}),50,20)
            client=SourceInventoryClient(producer,Path(temp))
            first=client.generate(messages())
            second=client.generate(messages('E08'))
            self.assertEqual(first.provider_requests,1)
            self.assertEqual(second.provider_requests,0)
            self.assertEqual(second.input_tokens,0)
            self.assertEqual(json.loads(second.content)['source_plans'][0]['evidence_id'],'E08')
            producer.generate.assert_called_once()
            packet=json.loads(producer.generate.call_args.args[0][1]['content'])
            self.assertEqual(set(packet),{'evidence'})

    def test_unknown_attempt_is_not_repeated(self):
        with TemporaryDirectory() as temp:
            producer=Mock(model='qwen3.8-flash');producer.generate.side_effect=GenerationError('timeout')
            client=SourceInventoryClient(producer,Path(temp))
            with self.assertRaises(GenerationError) as first:client.generate(messages())
            self.assertIsNone(first.exception.generation.input_tokens)
            with self.assertRaises(GenerationError) as second:client.generate(messages())
            self.assertEqual(second.exception.kind,'inventory_pending')
            self.assertEqual(second.exception.generation.provider_requests,0)
            producer.generate.assert_called_once()

    def test_runtime_read_only_miss_does_not_call_a_model(self):
        with TemporaryDirectory() as temp:
            producer=Mock(model='qwen3.8-flash')
            client=SourceInventoryClient(producer,Path(temp),allow_generation=False)
            with self.assertRaises(GenerationError) as result:client.generate(messages())
            self.assertEqual(result.exception.kind,'inventory_not_warmed')
            self.assertEqual(result.exception.generation.input_tokens,0)
            producer.generate.assert_not_called()

    def test_wrong_source_identity_is_never_cached(self):
        with TemporaryDirectory() as temp:
            producer=Mock(model='qwen3.8-flash');producer.generate.return_value=Generation(json.dumps({'source_plans':[
                {'evidence_id':'invented','propositions':['错误映射']}]}),50,20)
            client=SourceInventoryClient(producer,Path(temp))
            with self.assertRaises(GenerationError):client.generate(messages())
            self.assertEqual(len(list(Path(temp).glob('*.json'))),1)  # only the attempt marker

    def test_source_change_invalidates_the_cache(self):
        with TemporaryDirectory() as temp:
            producer=Mock(model='qwen3.8-flash');producer.generate.return_value=Generation(json.dumps({'source_plans':[
                {'evidence_id':'E01','propositions':['示例记录']}]}),50,20)
            client=SourceInventoryClient(producer,Path(temp))
            client.generate(messages());client.generate(messages(text='申请人须为全日制在册成员。'))
            self.assertEqual(producer.generate.call_count,2)
