from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from src.web_rag import LiveRAG


class RagLifecycleTests(TestCase):
    def test_evicted_engine_closes_after_last_inflight_snapshot_reference(self):
        import gc
        from types import SimpleNamespace
        from weakref import finalize
        from src.web_runtime import RuntimeRegistry
        with TemporaryDirectory() as root:
            def snapshot(number):
                engine=LiveRAG(Path(root),Path(root)/'events')
                client=Mock()
                engine._client_finalizer=finalize(engine,client.close)
                return SimpleNamespace(rag=engine,corpus=SimpleNamespace(directory=Path('v'+str(number)),fingerprint=str(number))),client
            initial,_=snapshot(2)
            registry=RuntimeRegistry(Path(root),Path(root),initial)
            held,client=snapshot(3)
            registry._snapshots['v3']=held
            for number in (4,5,6):
                fresh,_=snapshot(number)
                with patch('src.web_runtime.RuntimeSnapshot',return_value=fresh):registry.load(fresh.corpus)
            gc.collect();client.close.assert_not_called()
            del held
            gc.collect();client.close.assert_called_once()

    def test_failed_initialization_closes_created_vector_connection(self):
        with TemporaryDirectory() as folder:
            corpus = Mock(collection='sxufe_rag_stage10_v20')
            corpus.chunks.return_value = []
            client = Mock()
            engine = LiveRAG(Path(folder), Path(folder)/'events.jsonl', corpus=corpus)
            with patch('src.web_rag.load_api_key', return_value='fixture-only'), patch.object(engine, 'verify_source_files'), \
                    patch('src.web_rag.connect_milvus', return_value=(client, Mock())), \
                    patch('src.web_rag.MilvusVectorStore', side_effect=RuntimeError('initialization failure')):
                with self.assertRaises(RuntimeError): engine.initialize()
            client.close.assert_called_once()
            self.assertIsNone(engine._pipeline)

    def test_one_shot_probe_closes_engine_even_when_question_fails(self):
        from src.ingestion_worker import execute
        job = {'id':'fixture','stage': 'probe', 'release': 'v20', 'payload': {'corpus_sha256': 'a'*64, 'question': '办理要求？'}}
        corpus = Mock(fingerprint='a'*64)
        with TemporaryDirectory() as folder, patch('src.ingestion_worker.validate_release', return_value=(corpus, {})), \
                patch('src.web_rag.LiveRAG') as factory:
            factory.return_value.answer.side_effect = RuntimeError('provider failure')
            with self.assertRaises(RuntimeError): execute(Path(folder), job, Mock())
            factory.return_value.close.assert_called_once()
