"""Run an explicitly approved H plan once. HTTP is gated by a durable per-run ledger."""

import argparse
import json
import os
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from time import perf_counter

from requests.exceptions import ConnectTimeout

from .llm_client import GenerationError, make_generation_client
from .qa import QAService
from .qa_run_plan import (IDS, LEGACY_PLAN, ROOT, V4_PLAN, case_spec, check_wire, configuration,
                          digest, frozen_cases, input_hashes, json_bytes, plan_profile, run_directory, timestamp,
                          protocol_hashes, v4_protocol_hashes, write_record)

TRANSITIONS = {"pending": {"in_flight", "failed"}, "in_flight": {"succeeded", "failed", "unknown"}}


@contextmanager
def private_http():
    # Requests/urllib3 may inherit a process-wide HTTP wire debug level.
    previous = HTTPConnection.debuglevel
    HTTPConnection.debuglevel = 0
    try:
        yield
    finally:
        HTTPConnection.debuglevel = previous


def credential(root):
    from dotenv import dotenv_values

    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key:
        key = (dotenv_values(root.parents[2] / ".env", interpolate=False).get("DASHSCOPE_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("Credential missing")
    return key


class RunLedger:
    def __init__(self, directory, plan_sha256):
        self.directory = directory
        write_record(directory / "started.json", {"plan_sha256": plan_sha256, "started_utc": timestamp(),
                                                   "resume_allowed": False, "initial_state": "pending", "question_ids": IDS})
        self.states = dict.fromkeys(IDS, "pending")
        self.attempts = 0

    def transition(self, qid, state, **details):
        previous = self.states[qid]
        if state not in TRANSITIONS.get(previous, ()):
            raise RuntimeError("Invalid request state transition")
        write_record(self.directory / f"{qid}.{state}.json", {"case_id": qid, "from": previous,
                     "state": state, "utc": timestamp(), "resume_allowed": False, **details})
        self.states[qid] = state

    def check_remaining(self, qid):
        if (self.attempts >= len(IDS) or qid != IDS[self.attempts] or self.states[qid] != "pending"
                or any(self.states[prior] != "succeeded" for prior in IDS[:self.attempts])):
            raise RuntimeError("No authorized POST remaining for this question")

    def begin(self, qid):
        self.check_remaining(qid)
        self.transition(qid, "in_flight", post_attempt=self.attempts + 1)
        self.attempts += 1


def request_bytes(value):
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, bytes):
        return value
    raise ValueError("SDK request has no byte body")


class AuditedSend:
    def __init__(self, ledger, case, spec, key, verify_inputs, post, plan_version):
        self.ledger, self.case, self.spec = ledger, case, spec
        self.key, self.verify_inputs, self.post = key, verify_inputs, post
        self.plan_version = plan_version

    def __call__(self, url, **kwargs):
        qid = self.case["case_id"]
        self.ledger.check_remaining(qid)
        profile = plan_profile(self.plan_version)
        if url != profile.base_address + profile.path or kwargs.get("allow_redirects") is not False or kwargs.get("timeout") != profile.timeout:
            raise ValueError("HTTP options differ from the approved plan")
        if kwargs.get("stream", False) is not False:
            raise ValueError("Streaming is disabled")
        raw = request_bytes(kwargs.get("data"))
        check_wire(raw, self.case, self.spec, plan_version=self.plan_version)
        if self.key.encode() in raw:
            raise ValueError("Credential in request body")
        self.verify_inputs()
        directory = self.ledger.directory
        write_record(directory / f"{qid}.request.json", {"url": url, "body_utf8": raw.decode(),
                     "sha256": digest(raw), "headers_saved": False, "timeout_seconds": profile.timeout,
                     "allow_redirects": False})
        self.ledger.begin(qid)
        started = perf_counter()
        try:
            with private_http():
                response = self.post(url, **kwargs)
            content = response.content
            if not isinstance(content, bytes):
                raise ValueError("HTTP response body unavailable")
        except (Exception, KeyboardInterrupt) as error:
            state = "failed" if isinstance(error, ConnectTimeout) else "unknown"
            self.ledger.transition(qid, state, error_type=type(error).__name__, http_response_received=False)
            raise
        self.save_response(qid, response.status_code, content, (perf_counter() - started) * 1000)
        if self.key.encode() in content:
            raise GenerationError("credential_in_response")
        return response

    def save_response(self, qid, status_code, raw, elapsed_ms):
        # Store the exact received entity body unless the provider echoed the credential.
        key = self.key.encode()
        safe = raw.replace(key, b"[redacted]")
        with (self.ledger.directory / f"{qid}.response.body").open("xb") as stream:
            stream.write(safe)
            stream.flush()
            os.fsync(stream.fileno())
        write_record(self.ledger.directory / f"{qid}.response.json", {"http_status": status_code,
                     "elapsed_ms": elapsed_ms, "stored_body_sha256": digest(safe), "credential_redacted": safe != raw})


def verify_inputs(root, frozen):
    if input_hashes(root) != frozen:
        raise ValueError("Frozen implementation or inputs changed")


def verified_plan(plan_path, approved_sha256, root):
    raw = plan_path.read_bytes()
    if not approved_sha256 or digest(raw) != approved_sha256:
        raise PermissionError("Explicit approval of this exact H plan is required")
    plan = json.loads(raw)
    plan_version = plan["plan_version"]
    directory = run_directory(root, plan["run_id"], plan_version)
    if plan_path.resolve() != directory.absolute() / "plan.json":
        raise ValueError("Plan path does not match its run ID")
    if json.loads((directory / "plan_seal.json").read_bytes()) != {"plan_sha256": approved_sha256, "run_id": plan["run_id"]}:
        raise ValueError("Plan differs from its creation seal")
    current = configuration() if plan_version == LEGACY_PLAN else configuration(plan_version)
    if plan["configuration"] != current:
        raise ValueError("H plan configuration changed")
    verify_inputs(root, plan["frozen_sha256"])
    if plan_version != LEGACY_PLAN:
        expected = v4_protocol_hashes(root) if plan_version == V4_PLAN else protocol_hashes(root, plan_version)
        if plan.get("protocol_sha256") != expected:
            raise ValueError("Protocol fingerprint changed")
    cases = frozen_cases(root) if plan_version == LEGACY_PLAN else frozen_cases(root, plan_version=plan_version)
    if tuple(spec["case_id"] for spec in plan["questions"]) != IDS:
        raise ValueError("The plan must contain exactly P01 through P05")
    for case, spec in zip(cases, plan["questions"], strict=True):
        if any(spec.get(key) != value for key, value in case_spec(case).items()):
            raise ValueError("Question or evidence differs from the approved plan")
    return plan, cases


def answer_once(case, spec, ledger, key, verify, plan_version):
    client = make_generation_client(key, approved=True, schema_version=plan_profile(plan_version).schema_version)
    sdk_call = client.transport.sdk_call

    def audited_sdk_call(**kwargs):
        session = kwargs["session"].session
        if session.trust_env or any(adapter.max_retries.total != 0 for adapter in session.adapters.values()):
            raise RuntimeError("Unsafe HTTP session options")
        session.post = AuditedSend(ledger, case, spec, key, verify, session.post, plan_version)
        return sdk_call(**kwargs)

    client.transport.sdk_call = audited_sdk_call
    return QAService(client).answer(case["question"], case["ranked"])


def execute(plan_path, *, approved_sha256=None, root=ROOT):
    plan, cases = verified_plan(plan_path, approved_sha256, root)
    directory = run_directory(root, plan["run_id"], plan["plan_version"])
    key = credential(root)
    ledger = RunLedger(directory, approved_sha256)

    def verify():
        if digest(plan_path.read_bytes()) != approved_sha256:
            raise ValueError("Approved plan was modified")
        verify_inputs(root, plan["frozen_sha256"])

    for case, spec in zip(cases, plan["questions"], strict=True):
        qid = case["case_id"]
        try:
            result = answer_once(case, spec, ledger, key, verify, plan["plan_version"])
            safe = json_bytes(result)
            if key.encode() in safe:
                raise ValueError("Credential in QA result")
            write_record(directory / f"{qid}.qa.json", result)
            if ledger.states[qid] in {"pending", "in_flight"}:
                completed = (directory / f"{qid}.response.json").is_file()
                state = ("succeeded" if not result["failure"] else "failed") if completed else (
                    "unknown" if ledger.states[qid] == "in_flight" else "failed")
                ledger.transition(qid, state, failure=result["failure"], http_response_received=completed)
        except (Exception, KeyboardInterrupt) as error:
            current = ledger.states[qid]
            if current in {"pending", "in_flight"}:
                completed = (directory / f"{qid}.response.json").is_file()
                state = "unknown" if current == "in_flight" and not completed else "failed"
                ledger.transition(qid, state, error_type=type(error).__name__, http_response_received=completed)
        if ledger.states[qid] != "succeeded":
            break
    summary = {"run_id": plan["run_id"], "state": "completed" if ledger.attempts == len(IDS) and
               all(state == "succeeded" for state in ledger.states.values()) else "stopped",
               "post_attempts": ledger.attempts, "questions": ledger.states, "resume_allowed": False}
    write_record(directory / "run_summary.json", summary)
    return summary


def inspect_states(directory):
    """Read-only view of interrupted runs; a leftover in-flight request is indeterminate."""
    if not (directory / "started.json").is_file():
        raise ValueError("No reserved run")
    states = {}
    for qid in IDS:
        states[qid] = next((state for state in ("succeeded", "failed", "unknown")
                            if complete_state_record(directory / f"{qid}.{state}.json", qid, state)), None)
        if states[qid] is None:
            states[qid] = "unknown" if (directory / f"{qid}.in_flight.json").exists() else "pending"
    return states


def complete_state_record(path, qid, state):
    try:
        event = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False
    return isinstance(event, dict) and event.get("case_id") == qid and event.get("state") == state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--approved-plan-sha256")
    args = parser.parse_args()
    try:
        summary = execute(args.plan, approved_sha256=args.approved_plan_sha256)
    except Exception as error:
        raise SystemExit(f"H run blocked: {type(error).__name__}") from None
    print(json.dumps(summary))
    raise SystemExit(0 if summary["state"] == "completed" else 1)


if __name__ == "__main__":
    main()
