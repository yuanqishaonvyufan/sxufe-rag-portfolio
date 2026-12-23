"""从已审阅目录继承政策元数据，未知值不根据文件时间推断。"""

import json
import re
from copy import deepcopy
from hashlib import sha256

STRATEGY_VERSION = "task01-v1"


def document_type(document: dict) -> str:
    if "document_type" in document:
        return document["document_type"]
    title = document["title"]
    if "025200" in title:
        return "training_plan"
    if "培养管理办法" in title:
        return "training_regulations"
    if "一次性求职补贴" in title:
        return "job_subsidy_notice"
    raise ValueError(f"未配置文档类型：{title}")


def attachment_status(document: dict) -> dict:
    missing = document.get("attachments_missing", [])
    external = document.get("external_materials_not_in_corpus", [])
    status = "missing" if missing else "included" if document.get("attachments_present") else "not_declared"
    return {"status": status, "present": deepcopy(document.get("attachments_present", {})), "missing": list(missing), "external_materials_missing": list(external)}


def document_metadata(document: dict) -> dict:
    kind = document_type(document)
    version_status = "unknown" if document["policy_version"] is None else "identified_current_validity_unknown"
    effective_status = "unknown"
    if "历史批次" in document["current_validity"]:
        version_status, effective_status = "identified_historical_batch", "historical_batch_availability_unknown"
    return {
        "document_id": document["doc_id"], "source_file": document["source"],
        "source_sha256": document["doc_id"], "document_type": kind,
        "document_title": document["title"], "policy_version": document["policy_version"],
        "version_status": version_status, "applicable_cohort": document["applicable_cohort"],
        "issue_date": document.get("issued_date"), "effective_status": effective_status,
        "effective_status_note": document["current_validity"],
        "attachment_status": attachment_status(document), "version": document["version"],
    }


def notice_metadata(document: dict, text: str) -> dict:
    year = int(document["issued_date"][:4]) if document.get("issued_date") else None
    cohort = re.search(r"(\d{4})届", document.get("applicable_cohort") or "")
    events = []
    for deadline in document.get("deadlines", []):
        if re.sub(r"\s+", "", deadline["raw_text"]) in re.sub(r"\s+", "", text):
            events.append(deepcopy(deadline))
    return {
        "notice_context": {"issue_year": year, "graduating_year": int(cohort[1]) if cohort else None, "student_submission_deadline": document.get("student_submission_deadline"), "payment_date": document.get("payment_date")},
        "date_events": events,
    }


def build_chunk(section, document: dict) -> dict:
    spans = [line.span() for line in section.lines]
    pages = sorted({span["pdf_page"] for span in spans})
    text = "\n".join(line.text for line in section.lines)
    identity = [STRATEGY_VERSION, document["doc_id"], section.section_id, spans, text]
    chunk_id = sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    chunk = {
        **document_metadata(document), "chunk_id": chunk_id, "strategy_version": STRATEGY_VERSION,
        "chapter": section.chapter, "section": section.section, "section_id": section.section_id,
        "article_id": section.article_id, "chunk_kind": section.kind,
        "pdf_pages": pages, "page_start": min(pages), "page_end": max(pages),
        "text": text, "source_spans": spans,
    }
    if chunk["document_type"] == "job_subsidy_notice":
        chunk.update(notice_metadata(document, text))
    return chunk
