"""Bind checked course rows to the physical PDF and exact layout line."""

import json
import re
from hashlib import sha256
from pathlib import Path

from .citation_generator import citation_matches_source, source_metadata

ROOT = Path(__file__).resolve().parents[1]


def course_passages(source):
    if source.get("chunk_kind") != "table":
        return []
    registry = ROOT / "knowledge_base/structured_evidence/web_course_rows.json"
    try:
        records = json.loads(registry.read_bytes())
    except (OSError, ValueError):
        return []
    result = []
    for row in records:
        if row["chunk_id"] != source["chunk_id"]:
            continue
        quote, page = row["quote"], row["pdf_page"]
        text = next((p["text"] for p in source["table_layout"] if p["pdf_page"] == page), "")
        if sha256(text.encode()).hexdigest() != row["layout_sha256"] or text.splitlines().count(quote) != 1:
            continue
        try:
            pdf_hash = sha256((ROOT / "data/raw" / source["source_file"]).read_bytes()).hexdigest()
        except OSError:
            continue
        if pdf_hash != row["pdf_sha256"]:
            continue
        values = [str(row[key]) for key in ("credits", "hours", "semester")]
        compact = lambda s: re.sub(r"\s+", "", s)
        if not compact(quote).endswith(compact(row["name"]) + "".join(values)):
            continue
        labels = ("课程名称", "学分", "学时", "开课学期", "课程类别", "课程归属")
        texts = [row["name"], *values, row["category"], row["department"]]
        start = text.index(quote)
        cite = {**source_metadata(source), "evidence_id": source["evidence_id"], "chunk_id": source["chunk_id"],
                "anchor": quote, "quote": quote, "quote_source": "table_layout", "quote_pdf_page": page,
                "quote_start": start, "quote_end": start + len(quote), "anchor_start": start,
                "anchor_end": start + len(quote), "anchor_occurrence": 1, "anchor_origin": "program",
                "source_text_sha256": row["layout_sha256"], "verified_pdf_pages": [page],
                "validation_status": "valid", "semantic_status": "supported", "evidence_kind": "verified_course_row",
                "structured_table_row": {"row_header": row["name"], "physical_page": page,
                    "headers": [{"label": label, "column": i} for i, label in enumerate(labels)],
                    "cells": [{"text": value, "column": i} for i, value in enumerate(texts)],
                    "credit_cells": [], "parent_category": row["category"]}}
        if citation_matches_source(cite, source):
            result.append((f'培养方案列有《{row["name"]}》，属于{row["category"]}，'
                           f'{row["credits"]}学分、{row["hours"]}学时，安排在第{row["semester"]}学期。', [cite]))
    return result
