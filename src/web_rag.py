"""Wire the accepted RAG modules for live questions. No gold, frozen answers, or index writes."""

import json
import os
import re
from pathlib import Path
from hashlib import sha256
from threading import Lock
from time import perf_counter
from datetime import datetime, timezone

from .bm25_search import BM25Index
from .chinese_tokenizer import ChineseTokenizer
from .embedding import DashScopeTransport, EmbeddingClient, EmbeddingProfile
from .hybrid_search import HybridRetriever
from .llm_client import make_generation_client
from .milvus_store import MilvusVectorStore, StoreSettings, connect_milvus, corpus_fingerprint
from .generated_web_qa import GeneratedWebQA, VERSION as GENERATED_VERSION, REVIEW_VERSION
from .narrative_schema import SCOPED_VERSION
from .web_observability import request_id, record_usage, redact, provider_usage
from .embedding import EmbeddingError
from .llm_client import GenerationError
from .web_conversation import ConversationResolver, retrieval_question
from .generation_config import WEB_GENERATED_PROFILE, WEB_REVIEW_PROFILE
from .generation_config import ATOMIC_PROFILE, ATOMIC_REVIEW_PROFILE, ATOMIC_PLAN_PROFILE,INVENTORY_PROFILE
from .atomic_web_qa import AtomicWebQA
from .atomic_schema import VERSION as ATOMIC_VERSION, REVIEW_VERSION as ATOMIC_REVIEW_VERSION, PLAN_VERSION, PLANNED_REVIEW_VERSION,INVENTORY_VERSION,SOURCE_COVERAGE_VERSION
from .source_inventory import SourceInventoryClient
from .linked_context import expand_linked_context,expand_short_document_context
from .reranker import RerankError
from uuid import uuid4
from weakref import finalize
from .reranker import DashScopeRerankTransport, Reranker
from .vector_search import VectorRetriever
from .web_retrieval import search_evidence
from .web_corpus import WebCorpus


def load_api_key(root):
    import os
    from dotenv import dotenv_values

    if key_path := os.environ.get("SXUFE_DASHSCOPE_KEY_FILE"):
        try:
            key = Path(key_path).read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
        if not key:
            raise RuntimeError("无法加载 DashScope 运行时密钥。")
        return key
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key:
        for location in (root / ".env", root.parents[2] / ".env"):
            key = (dotenv_values(location, interpolate=False).get("DASHSCOPE_API_KEY") or "").strip()
            if key:
                break
    if not key:
        raise RuntimeError("请在项目 .env 中配置 DASHSCOPE_API_KEY，或设置同名环境变量。")
    return key


def is_followup(question):
    """Recognize conversational references, independently of school topic or answers."""
    text = question.strip()
    if text.startswith(("那", "那么", "还有", "这个", "这些", "上述", "它", "另外呢", "刚才", "上一条", "上面")):
        return True
    if len(text) > 40:
        return False
    return bool(re.match(
        r"^(?:具体|详细|展开|细说|继续|再说|补充|能(?:再)?展开|可以(?:再)?详细|"
        r"(?:条件|要求|材料|流程|步骤|时间|学分|标准|范围|内容|规定)(?:具体|详细|是|有|要|呢|怎么|如何|多少|哪些|什么|啥))",
        text,
    ))


def contextual_question(question, messages):
    """Anchor an elliptical question to the latest explicit user topic, never a model answer."""
    if not is_followup(question):
        return question
    for message in reversed(messages):
        result = message.get("result") or {}
        if message["state"] != "complete" or result.get("scope_status") in {"OUT_OF_SCOPE", "UNCERTAIN"}:
            continue
        previous = message["question"].strip()
        # Short follow-ups cannot displace their antecedent, even if a prior reply was off-topic.
        if not is_followup(previous):
            return "此前用户问题：" + previous[:700] + "\n本次用户追问：" + question
    return question


class RetrievalFailure(RuntimeError):
    def __init__(self, stage, message):
        super().__init__(message)
        self.stage = stage


def recent_history(messages):
    history = []
    for message in messages:
        result = message.get("result") or {}
        if message["state"] != "complete" or result.get("scope_status") in {"OUT_OF_SCOPE", "UNCERTAIN"}:
            continue
        sources = list(dict.fromkeys(c["source_file"] for c in result.get("citations", [])))
        history.append({"question": message["question"][:300], "verified_sources": sources})
    return history[-3:]


class LiveRAG:
    generation_reservation = (WEB_GENERATED_PROFILE.max_input_tokens + WEB_GENERATED_PROFILE.max_output_tokens
                              + WEB_REVIEW_PROFILE.max_input_tokens + WEB_REVIEW_PROFILE.max_output_tokens)
    def __init__(self, root: Path, log_path: Path, *, corpus=None, log_questions=True):
        self.atomic_qa = os.environ.get("SXUFE_QA_ENGINE", "legacy") == "atomic"
        self.inventory_qa=self.atomic_qa and os.environ.get('SXUFE_SOURCE_INVENTORY')=='1'
        self.separate_review=self.atomic_qa and os.environ.get('SXUFE_SEPARATE_REVIEW','1')=='1'
        self.scope_first = self.separate_review and os.environ.get('SXUFE_SCOPE_FIRST_REVIEW') == '1'
        self.quoted_truth = self.separate_review and os.environ.get('SXUFE_QUOTED_TRUTH') == '1'
        if self.atomic_qa:
            self.generation_reservation = 2 * (ATOMIC_PROFILE.max_input_tokens + ATOMIC_PROFILE.max_output_tokens
                                              + ATOMIC_REVIEW_PROFILE.max_input_tokens + ATOMIC_REVIEW_PROFILE.max_output_tokens)
            if self.separate_review:
                self.generation_reservation += 2 * (ATOMIC_REVIEW_PROFILE.max_input_tokens + ATOMIC_REVIEW_PROFILE.max_output_tokens)
            if os.environ.get('SXUFE_COVERAGE_PLANNER')=='1':
                self.generation_reservation += ATOMIC_PLAN_PROFILE.max_input_tokens + ATOMIC_PLAN_PROFILE.max_output_tokens
            if self.scope_first:
                self.generation_reservation += ATOMIC_REVIEW_PROFILE.max_input_tokens + ATOMIC_REVIEW_PROFILE.max_output_tokens
        self.log_questions = log_questions
        self.corpus = corpus or WebCorpus.baseline(root)
        self.root, self.log_path = root, log_path
        self._pipeline = None
        self._initialize_lock = Lock()
        self._log_lock = Lock()

    def log(self, event):
        if not self.log_questions:
            event = {key: value for key, value in event.items() if key not in {"question", "retrieval_query"}}
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({**event, "recorded_at": datetime.now(timezone.utc).isoformat(), "request_id": request_id.get()}, ensure_ascii=False) + "\n"
        with self._log_lock, self.log_path.open("a", encoding="utf8") as stream:
            stream.write(line)

    def rerank_event(self, event):
        record_usage("rerank_tokens", event.get("total_tokens"))
        self.log({"stage": "reranker", **event})

    def trace(self, record):
        import os

        trace_id = request_id.get() or uuid4().hex
        if os.environ.get("SXUFE_WEB_CAPTURE_TRACE") != "1":
            return trace_id
        directory = self.log_path.parent / "generation_traces"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / (trace_id + ".json")).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8")
        return trace_id

    def embedding_usage(self,tokens):
        record_usage("embedding_tokens",tokens)
        self.log({"stage":"embedding_usage","total_tokens":tokens})

    def initialize(self):
        with self._initialize_lock:
            if self._pipeline is None:
                self._initialize_pipeline()

    def _initialize_pipeline(self):
        from dashscope import TextEmbedding, TextReRank

        key = load_api_key(self.root)
        chunks = self.corpus.chunks()
        self.verify_source_files(chunks)
        client, types = connect_milvus(approved=True)
        try:
            store = MilvusVectorStore(client, types, StoreSettings(
                collection_name=self.corpus.collection, profile=EmbeddingProfile(), corpus_sha256=corpus_fingerprint(chunks)))
            store.open_readonly()
            self._originals = {chunk["chunk_id"]: chunk for chunk in chunks}
            embedding = EmbeddingClient(DashScopeTransport(TextEmbedding, key, authorized=True,
                on_usage=self.embedding_usage), log=self.log)
            vector = VectorRetriever(embedding, store, chunks)
            cache = os.environ.get("SXUFE_BM25_CACHE")
            tokenizer = ChineseTokenizer(Path(cache)) if cache else None
            lexical = BM25Index(chunks, tokenizer=tokenizer)
            reranker = Reranker(DashScopeRerankTransport(TextReRank.call, key, approved=True,
                on_event=self.rerank_event))
            retriever = HybridRetriever(lexical.search, vector.search, reranker=reranker)
            qa_type = AtomicWebQA if self.atomic_qa else GeneratedWebQA
            generation_version = ATOMIC_VERSION if self.atomic_qa else GENERATED_VERSION
            review_version = ATOMIC_REVIEW_VERSION if self.atomic_qa else REVIEW_VERSION
            if self.atomic_qa and os.environ.get('SXUFE_COVERAGE_PLANNER')=='1':review_version=PLANNED_REVIEW_VERSION
            if self.inventory_qa or self.scope_first:review_version=PLANNED_REVIEW_VERSION
            planner_options = {'planner':make_generation_client(key,approved=True,
                schema_version=SOURCE_COVERAGE_VERSION if self.inventory_qa else PLAN_VERSION,
                thinking_budget=int(os.environ.get('SXUFE_PLANNING_THINKING_BUDGET','0')),
                on_attempt=lambda e:self.log({'stage':'planning_http',**e}))} if self.atomic_qa and os.environ.get('SXUFE_COVERAGE_PLANNER')=='1' else {}
            if self.inventory_qa:
                directory=Path(os.environ.get('SXUFE_SOURCE_INVENTORY_CACHE',self.root/'outputs/source_inventory'))
                planner_options['source_inventory']=SourceInventoryClient(make_generation_client(key,approved=True,schema_version=INVENTORY_VERSION,
                    on_attempt=lambda e:self.log({'stage':'inventory_http',**e})),directory,allow_generation=False)
            if self.atomic_qa:planner_options['separate_review']=self.separate_review
            if self.atomic_qa:planner_options['scope_first']=self.scope_first
            if self.atomic_qa:planner_options['quoted_truth']=self.quoted_truth
            qa = qa_type(make_generation_client(key, approved=True, schema_version=generation_version,
                thinking_budget=int(os.environ.get('SXUFE_GENERATION_THINKING_BUDGET','0')) if self.atomic_qa else 0,
                model=os.environ.get('SXUFE_GENERATION_MODEL','qwen3.8-flash') if self.atomic_qa else 'qwen3.8-flash',
                on_attempt=lambda e: self.log({"stage": "generation_http", **e})),
                make_generation_client(key, approved=True, schema_version=review_version,
                model=os.environ.get("SXUFE_REVIEW_MODEL", "qwen3.8-flash") if self.atomic_qa else "qwen3.8-flash",
                on_attempt=lambda e: self.log({"stage": "grounding_http", **e})), trace=self.trace,**planner_options)
            self._resolver = ConversationResolver(make_generation_client(key, approved=True,
                schema_version="qa-conversation-v1.0.0",
                on_attempt=lambda e: self.log({"stage": "resolution_http", **e})), self.log)
            self._pipeline = (retriever, qa)
        except BaseException:
            client.close()
            raise
        self._client_finalizer = finalize(self, client.close)

    def close(self):
        """Only call after a one-shot engine is no longer in use; snapshots close on collection."""
        with self._initialize_lock:
            finalizer = getattr(self, '_client_finalizer', None)
            if finalizer is not None:
                finalizer()
            self._pipeline = None

    def verify_source_files(self, chunks):
        documents = {doc["document_id"]: doc for doc in self.corpus.catalog()["documents"]}
        for identifier, digest, name in {(c['document_id'], c["source_sha256"], c["source_file"]) for c in chunks}:
            doc = documents[identifier]
            if name != doc["source_file"] or sha256(self.corpus.source_path(doc).read_bytes()).hexdigest() != digest:
                raise ValueError("Source file no longer matches indexed chunks")

    def previous_citations(self, messages):
        from .citation_generator import citation_matches_source

        for message in reversed(messages):
            if message["state"] != "complete":
                continue
            citations = (message.get("result") or {}).get("citations", [])
            verified = [cite for cite in citations if cite["chunk_id"] in self._originals
                        and citation_matches_source(cite, self._originals[cite["chunk_id"]])]
            if verified:
                return verified
        return []

    def answer(self, question, messages):
        began = perf_counter()
        owned = provider_usage.get() is None
        token = provider_usage.set({}) if owned else None
        usage = provider_usage.get()
        result = None
        try:
            result = self._answer(question, messages)
            result['usage'].update({key: usage.get(key) for key in ('embedding_tokens', 'rerank_tokens')})
            return result
        finally:
            event = {'stage': 'request_completed', 'elapsed_ms': round((perf_counter()-began)*1000, 2),
                'failed': result is None or bool(result.get('failure')),
                'usage': (result or {}).get('usage', {}), 'provider_usage': dict(usage),
                'release': self.corpus.directory.name}
            try:
                self.log(event)
            finally:
                if owned: provider_usage.reset(token)

    def _answer(self, question, messages):
        started = perf_counter()
        filtered = [m for m in messages if (m.get("result") or {}).get("scope_status") not in {"OUT_OF_SCOPE", "UNCERTAIN"}]
        self.log({"stage": "request_received", "question": redact(question)})
        try:
            self.initialize()
        except Exception:
            self.log({"stage": "failed", "kind": "retrieval_unavailable"})
            raise RetrievalFailure("retrieval_unavailable", "检索服务暂不可用，请检查本机 Milvus 和模型配置。") from None
        retriever, qa = self._pipeline
        try:
            conversation = self._resolver.resolve(question, messages)
        except GenerationError as error:
            self.log({"stage": "failed", "kind": "question_resolution_" + error.kind})
            raise RetrievalFailure("question_resolution_failed", "本次未能理解追问的对象，请稍后重新提问。") from None
        query = conversation["question"] if self.atomic_qa else retrieval_question(conversation["question"])
        history = conversation["history"]
        self.log({"stage": "request", "question": redact(question), "retrieval_query": redact(query),
                  "conversation_action": conversation["action"], "history_turns": len(history)})
        try:
            hits = retriever.search(query, top_k=10) if self.atomic_qa else search_evidence(retriever, query)
            if self.atomic_qa:
                hits = expand_linked_context(hits, self._originals)
                hits = expand_short_document_context(hits, self._originals)
        except (EmbeddingError, RerankError) as error:
            kind = "embedding_failed" if isinstance(error, EmbeddingError) else "rerank_failed"
            self.log({"stage": "failed", "kind": kind})
            raise RetrievalFailure(kind, "检索服务未能完成本次查询，请稍后再试。") from None
        except Exception:
            self.log({"stage": "failed", "kind": "retrieval_unavailable"})
            raise RetrievalFailure("retrieval_unavailable", "检索服务暂不可用，请检查本机 Milvus。") from None
        previous_citations = self.previous_citations(filtered)
        if self.atomic_qa and conversation['action']=='source':
            previous = next((m.get('result') or {} for m in reversed(filtered)
                             if m['state']=='complete' and (m.get('result') or {}).get('citations')), {})
            conversation={**conversation,'source_claims':previous.get('claims',[])}
        result = qa.answer(question, query, history, hits, started=started,
                           previous_citations=previous_citations, conversation=conversation)
        result["conversation"] = {key: conversation[key] for key in ("question", "action")}
        for field in ('citations', 'reference_citations'):
            for citation in result.get(field, []):
                chunk = getattr(self, '_originals', {}).get(citation['chunk_id'])
                if chunk:
                    citation['document_id'] = chunk['document_id']
        result['corpus_release'] = self.corpus.directory.name
        result['corpus_sha256'] = self.corpus.fingerprint
        result["conversation_context_used"] = conversation["action"] != "new_topic" and bool(history)
        result["latency_ms"]["question_resolution"] = conversation["elapsed_ms"]
        result["usage"]["answer_input_tokens"] = result["usage"]["input_tokens"]
        result["usage"]["answer_output_tokens"] = result["usage"]["output_tokens"]
        for key in ("input_tokens", "output_tokens"):
            current = result["usage"][key]
            result["usage"][key] = current + (conversation["usage"][key] or 0) if current is not None else None
            result["usage"]["resolution_" + key] = conversation["usage"][key]
        result["usage"]["generation_requests"] = result["usage"].get("generation_requests", 1) + bool(history)
        self.log({"stage": "generation_result", "model": result["model"],
                  "usage": result["usage"], "elapsed_ms": round((perf_counter() - started) * 1000, 2),
                  "status": result["status"], "scope_status": result["scope_status"],
                  "evidence_status": result["evidence_status"], "timing_ms": result["latency_ms"],
                  "failure": result.get("failure")})
        return result
