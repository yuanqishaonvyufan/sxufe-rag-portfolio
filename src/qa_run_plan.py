"""Build an immutable H run plan from the five historical Top10 inputs."""

import csv
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from .context_builder import PROMPT_VERSION as V4_PROMPT_VERSION, V3_PROMPT_VERSION as PROMPT_VERSION, build_context, build_messages
from .context_builder import COMPACT_PROMPT_VERSION, SOURCE_PROMPT_VERSION, EVIDENCE_PROMPT_VERSION
from .generation_config import COMPACT_FLASH_PROFILE, HISTORICAL_H_PROFILE as PROFILE, QWEN38_FLASH, SOURCE_FLASH_PROFILE, EVIDENCE_FLASH_PROFILE
from .llm_client import MESSAGE_OVERHEAD_RESERVE, prompt_bytes, response_format
from .question_coverage import plan_atomic_question, plan_question, plan_question_topics
from .qa_schema import SCHEMA_VERSION, schema_for

ROOT = Path(__file__).resolve().parents[1]
IDS = tuple(f"P{i:02}" for i in range(1, 6))
ENDPOINT = PROFILE.base_address + PROFILE.path
RANKINGS = "outputs/reranker_runs/task04b_20261113/reranker_results.jsonl"
CHUNKS = "knowledge_base/chunks.jsonl"
PILOTS = "evaluation/pilot_questions.csv"
HISTORY = "outputs/qa_live_runs/task05d_20261113_run01/requests"
LEGACY_PLAN = "task05h-v1"
V4_PLAN = "task05h-v4-final-v1"
COMPACT_PLAN = "task05j-v4.1"
FINAL_PLAN = "task05-final-v1"
MISSION_PLAN = "task05-final-mission-v1"
PLAN_VERSIONS = {"v3": LEGACY_PLAN, "v4": V4_PLAN, "v4.1": COMPACT_PLAN, "final": FINAL_PLAN, "mission": MISSION_PLAN}
PROMPT_VERSIONS = {LEGACY_PLAN: PROMPT_VERSION, V4_PLAN: V4_PROMPT_VERSION, COMPACT_PLAN: COMPACT_PROMPT_VERSION, FINAL_PLAN: SOURCE_PROMPT_VERSION, MISSION_PLAN: EVIDENCE_PROMPT_VERSION}
PLAN_PROFILES = {V4_PLAN: QWEN38_FLASH, COMPACT_PLAN: COMPACT_FLASH_PROFILE, FINAL_PLAN: SOURCE_FLASH_PROFILE, MISSION_PLAN: EVIDENCE_FLASH_PROFILE}


def plan_profile(plan_version):
    if plan_version == LEGACY_PLAN:
        return PROFILE
    if plan_version in PLAN_PROFILES:
        return PLAN_PROFILES[plan_version]
    raise ValueError("Unknown or unsupported H plan version")


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def write_record(path, value):
    with path.open("xb") as stream:
        stream.write(json_bytes(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def configuration(plan_version=LEGACY_PLAN):
    profile = plan_profile(plan_version)
    return {"provider": profile.provider, "model": profile.model, "endpoint": profile.base_address + profile.path,
            "prompt_version": PROMPT_VERSIONS[plan_version],
            "schema_version": profile.schema_version,
            "response_format_sha256": digest(json_bytes(response_format(profile))),
            "sdk_version": version("dashscope"), "python_version": sys.version.split()[0],
            "max_posts": len(IDS), "automatic_retries": 0, "allow_redirects": False,
            "timeout_seconds": profile.timeout, "max_input_tokens": profile.max_input_tokens,
            "max_output_tokens": profile.max_output_tokens, "context_window": profile.context_window,
            "resume_allowed": False}


def v4_protocol_hashes(root):
    return {"schema_sha256": digest(json_bytes(schema_for(SCHEMA_VERSION))),
            "system_prompt_sha256": digest((root / "prompts/system_prompt_v4.md").read_bytes()),
            "context_template_sha256": digest((root / "prompts/context_template_v4.md").read_bytes())}


def protocol_hashes(root, plan_version):
    if plan_version == V4_PLAN:
        return v4_protocol_hashes(root)
    if plan_version == COMPACT_PLAN:
        return {"schema_sha256": digest(json_bytes(schema_for(COMPACT_FLASH_PROFILE.schema_version))),
                "system_prompt_sha256": digest((root / "prompts/system_prompt_v4_1.md").read_bytes()),
                "context_template_sha256": digest((root / "prompts/context_template_v4_1.md").read_bytes())}
    if plan_version == FINAL_PLAN:
        return {"schema_sha256": digest(json_bytes(schema_for(SOURCE_FLASH_PROFILE.schema_version))),
                "system_prompt_sha256": digest((root / "prompts/system_prompt_final.md").read_bytes()),
                "context_template_sha256": digest((root / "prompts/context_template_final.md").read_bytes())}
    if plan_version == MISSION_PLAN:
        return {"schema_sha256": digest(json_bytes(schema_for(EVIDENCE_FLASH_PROFILE.schema_version))),
                "system_prompt_sha256": digest((root / "prompts/system_prompt_evidence.md").read_bytes()),
                "context_template_sha256": digest((root / "prompts/context_template_evidence.md").read_bytes())}
    raise ValueError("Plan version does not supply protocol fingerprints")


def validate_run_id(run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", run_id):
        raise ValueError("Invalid H run ID")


def run_directory(root, run_id, plan_version=LEGACY_PLAN):
    validate_run_id(run_id)
    plan_profile(plan_version)
    if plan_version == MISSION_PLAN:
        return root / "outputs/task05_final/mission_runs" / run_id
    prefix = {LEGACY_PLAN: "task05h_", V4_PLAN: "task05h_v4_", COMPACT_PLAN: "task05j_v4_1_", FINAL_PLAN: "task05_final_"}[plan_version]
    return root / "outputs/qa_live_runs" / f"{prefix}{run_id}"


def input_hashes(root):
    paths = [*(root / "src").glob("*.py"), *(root / "prompts").glob("*.md"),
             *(root / "knowledge_base/structured_evidence").glob("*.json"), *(root / "data/raw").glob("*.pdf"),
             *(root / "data/processed/pages").glob("*.jsonl"),
             *(root / name for name in (CHUNKS, PILOTS, RANKINGS, "knowledge_base/document_catalog.json", "pyproject.toml", "uv.lock")),
             *(root / HISTORY / f"{qid}.json" for qid in IDS)]
    return {path.relative_to(root).as_posix(): digest(path.read_bytes()) for path in sorted(paths)}


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def frozen_cases(root, *, plan_version=LEGACY_PLAN):
    plan_profile(plan_version)
    chunks = {chunk["chunk_id"]: chunk for chunk in read_rows(root / CHUNKS)}
    rankings = {row["question_id"]: row["ranking"] for row in read_rows(root / RANKINGS)}
    with (root / PILOTS).open(encoding="utf-8-sig", newline="") as stream:
        questions = {row["question_id"]: row["question"] for row in csv.DictReader(stream)}
    cases = []
    for qid in IDS:
        question = questions[qid]
        ranked = [{"chunk": chunks[row["chunk_id"]]} for row in rankings[qid][:10]]
        context = build_context(ranked)
        validate_historical_context(root, qid, question, context)
        if plan_version == LEGACY_PLAN:
            messages = build_messages(question, context, version=PROMPT_VERSION, required_aspects=plan_question(question)["aspects"])
        else:
            planner = (plan_atomic_question if plan_version in {COMPACT_PLAN, FINAL_PLAN, MISSION_PLAN} else plan_question_topics)(question)
            messages = build_messages(question, context, version=PROMPT_VERSIONS[plan_version], required_aspects=planner["aspects"],
                                      topic_hints=planner["topic_hints"])
        cases.append({"case_id": qid, "question": question, "ranked": ranked, "context": context, "messages": messages})
    return cases


def validate_historical_context(root, qid, question, context):
    record = json.loads((root / HISTORY / f"{qid}.json").read_bytes())
    body = record["body_utf8"].encode("utf-8")
    if digest(body) != record["body_sha256"]:
        raise ValueError("Historical request fingerprint mismatch")
    user = json.loads(body)["input"]["messages"][1]["content"][0]["text"]
    data, _ = json.JSONDecoder().raw_decode(user[user.index("{"):])
    entries = [{key: value for key, value in item.items() if key != "structured_evidence"} for item in context.values()]
    if len(entries) != 10 or data["question"] != question or data["evidence"] != entries:
        raise ValueError("Frozen Top10 changed")
    if qid in {"P01", "P02"} and not any(item.get("structured_evidence", {}).get("schema_version") ==
                                        "structured-table-v2.0.0" for item in context.values()):
        raise ValueError("Required verified table is unavailable")


def case_spec(case):
    return {"case_id": case["case_id"], "messages_sha256": digest(json_bytes(case["messages"])),
            "evidence_sha256": digest(json_bytes(list(case["context"].values()))),
            "chunk_ids": [item["chunk_id"] for item in case["context"].values()]}


def check_wire(raw, case, spec=None, *, plan_version=LEGACY_PLAN):
    profile = plan_profile(plan_version)
    body = json.loads(raw)
    parameters = body["parameters"]
    expected = [{"role": msg["role"], "content": [{"text": msg["content"]}]} for msg in case["messages"]]
    if (set(body) != {"model", "input", "parameters"} or body["model"] != profile.model
            or body["input"] != {"messages": expected} or parameters != {
                "response_format": response_format(profile), "temperature": 0, "max_tokens": profile.max_output_tokens,
                "result_format": "message", "enable_search": False, "enable_thinking": False}):
        raise ValueError("SDK request differs from the frozen profile")
    units = prompt_bytes(case["messages"]) + len(json_bytes(parameters["response_format"])) + MESSAGE_OVERHEAD_RESERVE
    if units > profile.max_input_tokens or units + parameters["max_tokens"] > profile.context_window:
        raise ValueError("Request exceeds the input or context guard")
    computed = {**case_spec(case), "request_body_sha256": digest(raw), "guard_units": units,
                "body_utf8_bytes": len(raw)}
    if spec is not None and spec != computed:
        raise ValueError("Request differs from the approved plan")
    return computed
