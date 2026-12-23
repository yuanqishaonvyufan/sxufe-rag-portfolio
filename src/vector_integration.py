"""Run the authorized Task 03-B corpus once. Logs contain metadata only."""

import argparse
import csv
import json
import logging
import math
import os
import re
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

from .embedding import EmbeddingClient, EmbeddingProfile, JsonCallLog, make_dashscope_transport
from .milvus_store import INDEX_NAME, METADATA_FIELDS, MilvusVectorStore, StoreSettings, connect_milvus, corpus_fingerprint
from .vector_evaluation import compare_rankings
from .vector_search import VectorRetriever, embedding_text

ROOT = Path(__file__).resolve().parents[1]
COLLECTION = "sxufe_rag_stage10_v1"
EXPECTED_BATCHES = [("document", count) for count in (10, 10, 10, 10, 10, 5)] + [("query", 1)] * 5


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def append_event(path, event):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def load_inputs(root):
    frozen = read_json(root / "outputs/audit/task03/input_hashes.json")
    frozen = {name: digest for name, digest in frozen.items() if name not in {"pyproject.toml", "uv.lock"}}
    for name, digest in frozen.items():
        if sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Task 03 frozen input changed")
    chunks = [json.loads(line) for line in (root / "knowledge_base/chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    gold = read_json(root / "evaluation/gold_evidence.json")
    bm25 = read_json(root / "outputs/bm25_metrics.json")
    with (root / "evaluation/pilot_questions.csv").open(encoding="utf-8-sig", newline="") as stream:
        questions = [(row["question_id"], row["question"]) for row in csv.DictReader(stream)]
    if len(chunks) != 55 or len(questions) != 5:
        raise ValueError("Unexpected corpus or question count")
    if questions != [(row["question_id"], row["query"]) for row in gold["questions"]]:
        raise ValueError("Gold queries do not match the original questions")
    if bm25["gold_sha256"] != frozen["evaluation/gold_evidence.json"]:
        raise ValueError("BM25 is bound to a different gold")
    return chunks, gold, bm25, frozen


class SingleAttemptCloudSession:
    """DashScope's session interface with a fixed request budget and no resends."""

    def __init__(self, session, audit_path, endpoint, previous_attempts=0):
        self.session = session
        self.audit_path = audit_path
        self.url = endpoint + "/services/embeddings/text-embedding/text-embedding"
        self.expected = None
        self.sent = False
        self.attempts = previous_attempts

    def post(self, *, url, **kwargs):
        if url != self.url or self.expected is None or self.sent:
            raise RuntimeError("Blocked unexpected or repeated cloud request")
        self.sent = True
        self.attempts += 1
        append_event(self.audit_path, {"request": self.attempts, "event": "http_attempt"})
        return self.session.post(url, allow_redirects=False, **kwargs)


class BudgetedSDK:
    def __init__(self, sdk, session, allowed_inputs, profile, audit_path, previous_calls=0):
        self.sdk, self.session, self.profile = sdk, session, profile
        self.allowed_inputs, self.audit_path = allowed_inputs, audit_path
        self.previous_calls = previous_calls
        self.calls = []
        self.query_ids = []

    def call(self, **kwargs):
        number = len(self.calls)
        if number >= len(self.allowed_inputs):
            raise RuntimeError("Cloud request budget exhausted")
        role, texts = self.allowed_inputs[number]
        if kwargs["input"] != texts or kwargs["text_type"] != role or kwargs["model"] != self.profile.model or kwargs["dimension"] != self.profile.dimension or kwargs["base_address"] != self.profile.endpoint:
            raise ValueError("Request is outside the approved input sequence or profile")
        event = {"request": self.previous_calls + number + 1, "role": role, "batch_size": len(texts)}
        if role == "query" and self.query_ids:
            event["question_id"] = self.query_ids.pop(0)
        self.calls.append(event)
        append_event(self.audit_path, {**event, "event": "sdk_attempt"})
        self.session.expected, self.session.sent = number, False
        try:
            response = self.sdk.call(session=self.session, **kwargs)
        finally:
            self.session.expected = None
        usage = response.usage or {}
        event["http_status"] = int(response.status_code)
        code = response.code
        if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", code):
            event["provider_code"] = code
        event["usage"] = {key: usage[key] for key in ("total_tokens", "input_tokens", "prompt_tokens") if type(usage.get(key)) is int}
        append_event(self.audit_path, {**event, "event": "provider_response"})
        return response


def local_insert_once(session, *, collection_name, data, timeout, expected_collection=COLLECTION):
    if collection_name != expected_collection:
        raise ValueError("Unexpected write target")
    headers = {"Request-Timeout": str(int(timeout))}
    if token := os.environ.get("SXUFE_MILVUS_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    response = session.post(
        "http://127.0.0.1:19530/v2/vectordb/entities/insert",
        json={"dbName": "default", "collectionName": collection_name, "data": data},
        headers=headers, timeout=timeout + 5, allow_redirects=False,
    )
    response.raise_for_status()
    body = response.json()
    if body.get("code") != 0:
        # Do not relay arbitrary response text into logs.
        raise RuntimeError(f"Milvus insert rejected with code {int(body['code'])}")
    return {"insert_count": body["data"]["insertCount"]}


def verify_readback(client, chunks, vectors, dimension, *, collection_name=COLLECTION):
    ids = [chunk["chunk_id"] for chunk in chunks]
    rows = client.get(collection_name, ids, output_fields=["chunk_id", "vector", "payload", *METADATA_FIELDS], timeout=15)
    by_id = {row["chunk_id"]: row for row in rows}
    if len(rows) != len(chunks) or set(by_id) != set(ids):
        raise ValueError("Readback IDs or row count mismatch")
    checks = []
    for chunk, expected in zip(chunks, vectors, strict=True):
        row = by_id[chunk["chunk_id"]]
        actual = row["vector"]
        if len(actual) != dimension or not all(math.isfinite(v) for v in actual):
            raise ValueError("Invalid vector on readback")
        max_error = max(abs(a - b) for a, b in zip(actual, expected, strict=True))
        if max_error > 1e-6 or not math.isclose(math.hypot(*actual), 1, abs_tol=1e-6):
            raise ValueError("Readback vector differs from original unit vector")
        if row["payload"] != chunk or any(row.get(field) != chunk[field] for field in METADATA_FIELDS):
            raise ValueError("Readback payload or metadata mismatch")
        checks.append({"chunk_id": chunk["chunk_id"], "dimension": dimension, "payload_equal": True, "metadata_equal": True, "max_abs_float32_error": max_error})
    return {"row_count": len(rows), "all_checks_passed": True, "rows": checks}


def record_results(path, gold, rankings):
    with path.open("x", encoding="utf-8") as stream:
        for question in gold["questions"]:
            for hit in rankings.get(question["question_id"], []):
                chunk = hit["chunk"]
                row = {key: chunk[key] for key in ("chunk_id", "source_file", "pdf_pages", "section", "article_id")}
                row.update(hit, question_id=question["question_id"], query=question["query"], text=chunk["text"])
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def provider_usage(path):
    events = [json.loads(line) for line in (path / "provider_calls.jsonl").read_text(encoding="utf-8").splitlines()]
    responses = [event for event in events if event["event"] == "provider_response"]
    usage = {
        "sdk_requests": sum(event["event"] == "sdk_attempt" for event in events),
        "http_attempts": sum(event["event"] == "http_attempt" for event in events),
        "responses": responses,
    }
    for role in ("document", "query"):
        values = [event["usage"].get("total_tokens", event["usage"].get("input_tokens", event["usage"].get("prompt_tokens"))) for event in responses if event["role"] == role]
        usage[f"{role}_tokens"] = sum(values) if None not in values else None
    usage["total_tokens"] = (
        usage["document_tokens"] + usage["query_tokens"]
        if usage["http_attempts"] == len(responses) and all(usage[f"{role}_tokens"] is not None for role in ("document", "query"))
        else None
    )
    return usage


def finalize(root, path):
    chunks, gold, bm25, frozen = load_inputs(root)
    local = {chunk["chunk_id"]: chunk for chunk in chunks}
    rankings = {}
    for question in gold["questions"]:
        qid = question["question_id"]
        file = path / f"{qid}_ranking.json"
        if not file.exists():
            continue
        hits = read_json(file)
        if len(hits) != 10 or [hit["rank"] for hit in hits] != list(range(1, 11)):
            raise ValueError(f"Invalid ranking for {qid}")
        for hit in hits:
            if local[hit["chunk"]["chunk_id"]] != hit["chunk"]:
                raise ValueError(f"Ranking payload changed for {qid}")
        rankings[qid] = hits
    completed = [question for question in gold["questions"] if question["question_id"] in rankings]
    missing = [question["question_id"] for question in gold["questions"] if question["question_id"] not in rankings]
    metrics = compare_rankings({**gold, "questions": completed}, bm25, rankings, run_kind="real_milvus")
    if missing:
        metrics["completed_questions_only_macro"] = metrics.pop("vector_macro_metrics")
        metrics["vector_macro_metrics"] = None
    metrics.update(
        bm25_macro_metrics=bm25["macro_metrics"], missing_questions=missing,
        input_sha256=frozen, profile_sha256=EmbeddingProfile().fingerprint,
        collection=COLLECTION, cutoffs=[3, 5, 10],
    )
    # Partial snapshots use their own subdirectory so full results can be saved later.
    output = path / "partial" if missing else path
    output.mkdir(exist_ok=True)
    usage = provider_usage(path)
    write_json(output / "api_usage.json", usage)
    write_json(output / "vector_metrics.json", metrics)
    record_results(output / "vector_results.jsonl", gold, rankings)
    return metrics


def prepare_credentials(dotenv_path):
    from dotenv import dotenv_values

    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key and dotenv_path is not None:
        key = (dotenv_values(dotenv_path, interpolate=False).get("DASHSCOPE_API_KEY") or "").strip()
    if not key:
        raise PermissionError("DASHSCOPE_API_KEY missing")
    os.environ["DASHSCOPE_API_KEY"] = key
    logging.disable(logging.CRITICAL)


def resume_queries(root, path, dotenv_path, repeat_p01=False):
    from requests import Session

    prepare_credentials(dotenv_path)
    chunks, gold, _, frozen = load_inputs(root)
    profile = EmbeddingProfile()
    settings = StoreSettings(profile=profile, corpus_sha256=corpus_fingerprint(chunks))
    config = read_json(path / "embedding_config.json")
    if config["profile_sha256"] != profile.fingerprint or config["inputs_sha256"] != frozen or config["corpus_sha256"] != settings.corpus_sha256:
        raise ValueError("Run fingerprint mismatch")
    if read_json(path / "readback_validation.json")["row_count"] != 55:
        raise ValueError("Missing complete readback")
    sdk_log = path / "provider_calls.jsonl"
    events = [json.loads(line) for line in sdk_log.read_text(encoding="utf-8").splitlines()]
    attempts = [event for event in events if event["event"] == "sdk_attempt"]
    http_count = sum(event["event"] == "http_attempt" for event in events)
    queries = [question for question in gold["questions"] if question["question_id"] != "P01" or repeat_p01]
    sent = {event.get("question_id") for event in attempts if event["role"] == "query"}
    queries = [question for question in queries if question["question_id"] not in sent]
    if len(attempts) < 7 or attempts[6]["role"] != "query":
        raise ValueError("Resume is for the original interrupted run")
    if not queries:
        return
    client, types = connect_milvus(approved=True)
    stage = "resume_readonly"
    try:
        store = MilvusVectorStore(client, types, settings)
        store.open_readonly()
        transport = make_dashscope_transport(approved=True)
        embedding = EmbeddingClient(transport, profile, log=JsonCallLog(path / "embedding_calls.jsonl"))
        retriever = VectorRetriever(embedding, store, chunks)
        with Session() as session:
            session.trust_env = False
            cloud = SingleAttemptCloudSession(session, sdk_log, profile.endpoint, http_count)
            allowed = [("query", embedding._prepare([question["query"]])) for question in queries]
            sdk = BudgetedSDK(transport.client, cloud, allowed, profile, sdk_log, len(attempts))
            sdk.query_ids = [question["question_id"] for question in queries]
            transport.client = sdk
            for question in queries:
                qid = question["question_id"]
                stage = qid
                vector = embedding.embed_query(question["query"])
                write_json(path / f"{qid}_query_vector.json", vector)
                hits = retriever.search_vector(vector)
                if len(hits) != 10 or any(hit["chunk"] is not retriever.originals[hit["chunk"]["chunk_id"]] for hit in hits):
                    raise ValueError("Top10 or original Chunk mapping mismatch")
                write_json(path / f"{qid}_ranking.json", hits)
                append_event(path / "integration_events.jsonl", {"stage": "query_search", "status": "passed", "question_id": qid, "hits": 10})
                print(f"{qid}: 10 results", flush=True)
    except Exception as error:
        append_event(path / "integration_events.jsonl", {"stage": stage, "status": "failed", "error_type": type(error).__name__})
        raise SystemExit(f"Resume stopped at {stage} ({type(error).__name__})") from None
    finally:
        client.close()


def run(root, dotenv_path):
    from requests import Session

    prepare_credentials(dotenv_path)
    chunks, gold, bm25, frozen = load_inputs(root)
    transport = make_dashscope_transport(approved=True)
    client, data_types = connect_milvus(approved=True)
    collections_before = set(client.list_collections(timeout=5))
    if COLLECTION in collections_before or client.has_collection(COLLECTION, timeout=5):
        raise FileExistsError("Target collection already exists")
    profile = EmbeddingProfile()
    settings = StoreSettings(collection_name=COLLECTION, profile=profile, corpus_sha256=corpus_fingerprint(chunks))
    path = root / "outputs/vector_runs" / ("task03b_" + datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f"))
    path.mkdir(parents=True, exist_ok=False)
    print(f"run_dir={path}", flush=True)
    write_json(path / "embedding_config.json", {"profile": asdict(profile), "profile_sha256": profile.fingerprint, "corpus_sha256": settings.corpus_sha256, "inputs_sha256": frozen, "batch_sizes": [10, 10, 10, 10, 10, 5], "document_count": 55, "query_count": 5})
    write_json(path / "preflight.json", {"dashscope": version("dashscope"), "pymilvus": version("pymilvus"), "server_version": client.get_server_version(timeout=5), "collection": COLLECTION, "collections_before": sorted(collections_before)})
    run_log = path / "integration_events.jsonl"
    sdk_log = path / "provider_calls.jsonl"
    stage = "setup"
    try:
        with Session() as cloud_http, Session() as milvus_http:
            cloud_http.trust_env = False
            milvus_http.trust_env = False
            cloud = SingleAttemptCloudSession(cloud_http, sdk_log, profile.endpoint)
            embedding = EmbeddingClient(transport, profile, log=JsonCallLog(path / "embedding_calls.jsonl"))
            docs = [embedding_text(chunk) for chunk in chunks]
            queries = [question["query"] for question in gold["questions"]]
            docs, queries = embedding._prepare(docs), embedding._prepare(queries)
            allowed = [("document", docs[start:start + 10]) for start in range(0, 55, 10)] + [("query", [query]) for query in queries]
            if [(role, len(texts)) for role, texts in allowed] != EXPECTED_BATCHES:
                raise ValueError("Unexpected batch sequence")
            sdk = BudgetedSDK(transport.client, cloud, allowed, profile, sdk_log)
            sdk.query_ids = [question["question_id"] for question in gold["questions"]]
            transport.client = sdk
            store = MilvusVectorStore(client, data_types, settings, insert_rows=lambda **kw: local_insert_once(milvus_http, **kw))
            retriever = VectorRetriever(embedding, store, chunks)

            stage = "document_embeddings"
            vectors = embedding.embed_documents(docs)
            if len(vectors) != 55 or len(sdk.calls) != 6:
                raise ValueError("Incomplete document embeddings")
            append_event(run_log, {"stage": stage, "status": "passed", "vectors": len(vectors)})
            stage = "collection_create_index"
            store.create_new()
            append_event(run_log, {"stage": stage, "status": "passed"})
            stage = "insert"
            store.insert(chunks, vectors)
            append_event(run_log, {"stage": stage, "status": "passed", "insert_count": 55})
            stage = "readback"
            write_json(path / "readback_validation.json", verify_readback(client, chunks, vectors, profile.dimension))
            store.open_readonly()
            collection = client.describe_collection(COLLECTION, timeout=10)
            index = client.describe_index(COLLECTION, INDEX_NAME, timeout=10)
            if collection.get("auto_id") is not False or collection.get("enable_dynamic_field") is not False or index.get("index_type") != "HNSW":
                raise ValueError("Unexpected live Collection configuration")
            if set(client.list_collections(timeout=5)) != collections_before | {COLLECTION}:
                raise ValueError("Unexpected change in Collection list")
            write_json(path / "milvus_collection.json", {"collection": collection, "index": index, "load_state": client.get_load_state(COLLECTION, timeout=10), "insert_count": 55, "previous_collections_preserved": True})
            append_event(run_log, {"stage": stage, "status": "passed", "row_count": 55})
            stage = "query_search"
            rankings = {}
            for question in gold["questions"]:
                qid = question["question_id"]
                vector = embedding.embed_query(question["query"])
                write_json(path / f"{qid}_query_vector.json", vector)
                hits = retriever.search_vector(vector)
                if len(hits) != 10 or any(hit["chunk"] is not retriever.originals[hit["chunk"]["chunk_id"]] for hit in hits):
                    raise ValueError("Top10 or original Chunk mapping mismatch")
                rankings[qid] = hits
                write_json(path / f"{qid}_ranking.json", hits)
                append_event(run_log, {"stage": stage, "status": "passed", "question_id": qid, "hits": 10})
            stage = "metrics"
            if len(sdk.calls) != 11 or cloud.attempts != 11:
                raise ValueError("Unexpected API request count")
            metrics = finalize(root, path)
            usage = provider_usage(path)
            append_event(run_log, {"stage": stage, "status": "passed", "questions": 5, "metrics": 8})
    except Exception as error:
        append_event(run_log, {"stage": stage, "status": "failed", "error_type": type(error).__name__})
        print(f"Stopped at {stage} ({type(error).__name__}). See sanitized run events.", flush=True)
        # Provider and SDK exceptions may carry raw payloads.
        raise SystemExit(1) from None
    finally:
        client.close()
    print(json.dumps({"collection": COLLECTION, "rows": 55, "api_usage": {k: v for k, v in usage.items() if k != "responses"}, "macro_metrics": metrics["vector_macro_metrics"]}, ensure_ascii=False))
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approved", action="store_true", help="Execute the authorized corpus and five cloud queries")
    parser.add_argument("--credential-env-file", type=Path, help="Explicit local dotenv credential source")
    parser.add_argument("--resume-queries", type=Path, help="Read-only continuation of the interrupted run")
    parser.add_argument("--approved-repeat-p01", action="store_true", help="Separate explicit approval for a second P01 embedding")
    args = parser.parse_args()
    if not args.approved:
        parser.error("Explicit Task 03-B authorization is required")
    if args.resume_queries:
        resume_queries(ROOT, args.resume_queries, args.credential_env_file, args.approved_repeat_p01)
    else:
        run(ROOT, args.credential_env_file)


if __name__ == "__main__":
    main()
