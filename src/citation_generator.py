"""Locate an anchor in an original chunk and copy a continuous source excerpt."""

import re
import unicodedata
from hashlib import sha256
from difflib import SequenceMatcher
from .structured_evidence import verified_region
from .source_locations import source_location_label

SENTENCE_END = re.compile(r"[。！？!?]+[”’」』）】]*|\n\s*\n")
TOPIC_BOUNDARY = re.compile(r"\n\s*\n|(?m:^\s*第[零〇一二三四五六七八九十百0-9]+[条章])")
EXACT_BOUNDARY = re.compile(r"\n[ \t]*\n|(?m:^[ \t]*第[零〇一二三四五六七八九十百0-9]+[条章])")
SOURCE_FIELDS = ("source_file", "pdf_pages", "chapter", "section", "section_id", "article_id",
                 "policy_version", "applicable_cohort", "effective_status", "issue_date")
TABLE_HEADER = {"项目", "类别", "课程类别", "课程名称", "学分", "学时", "开课学期", "课程归属", "学分分配"}


def normalize_with_offsets(text):
    """Fold width and canonical accents, mapping each output char to a half-open source span."""
    pieces, offsets = [], []
    start = 0
    while start < len(text):
        end = start + 1
        while end < len(text) and (unicodedata.category(text[end]).startswith("M") or text[end] in "ﾞﾟ"):
            end += 1
        cluster = "".join(unicodedata.normalize("NFKC", char) if "\uff00" <= char <= "\uffef" else char
                          for char in text[start:end])
        cluster = "".join(char for char in unicodedata.normalize("NFC", cluster) if not char.isspace())
        pieces.append(cluster)
        offsets.extend([(start, end)] * len(cluster))
        start = end
    return "".join(pieces), offsets


def find_spans(text, anchor):
    normalized, offsets = normalize_with_offsets(text)
    return {(offsets[match.start()][0], offsets[match.start() + len(anchor) - 1][1])
            for match in re.finditer(f"(?={re.escape(anchor)})", normalized)}


def anchor_locations(source, anchor):
    # The layout is another saved transcription of the same original table, not metadata to search.
    body = [("text", None, source["text"], start, end) for start, end in find_spans(source["text"], anchor)]
    if body or source.get("chunk_kind") != "table":
        return body
    return [("table_layout", page["pdf_page"], page["text"], start, end)
            for page in source.get("table_layout", []) if page["pdf_page"] in source["pdf_pages"]
            for start, end in find_spans(page["text"], anchor)]


def adjacent_header(text, left, right):
    if not left:
        return left
    previous = text.rfind("\n", 0, left - 1) + 1
    headers = re.split(r" {2,}|\t+", text[previous:left - 1].strip())
    cells = re.split(r" {2,}|\t+", text[left:right].strip())
    if len(headers) >= 2 and len(headers) == len(cells) and set(headers) <= TABLE_HEADER:
        return previous
    return left


def excerpt_span(text, start, end, *, table, layout=False):
    if table:
        left = text.rfind("\n", 0, start) + 1
        right = text.find("\n", end)
        right = len(text) if right < 0 else right
        if "\n" not in text[left:right]:
            left = adjacent_header(text, left, right)
        return left, right
    boundaries = [match.end() for match in SENTENCE_END.finditer(text)]
    left = max((boundary for boundary in boundaries if boundary <= start), default=0)
    right = next((boundary for boundary in boundaries if boundary >= end), len(text))
    while left < start and text[left].isspace():
        left += 1
    return left, right


def topic_span(text, start, end):
    boundaries = [0, len(text), *(match.start() for match in TOPIC_BOUNDARY.finditer(text))]
    return max(pos for pos in boundaries if pos <= start), min(pos for pos in boundaries if pos >= end)


def expand_excerpt(text, start, end, fact_text):
    """Expand using literal shared phrases within one topic, never generate source wording."""
    block_left, block_right = topic_span(text, start, end)
    normalized, offsets = normalize_with_offsets(text[block_left:block_right])
    fact = normalize_with_offsets(fact_text)[0]
    spans = [(start, end)]
    for match in SequenceMatcher(None, fact, normalized, autojunk=False).get_matching_blocks():
        if match.size >= 4:
            spans.append((block_left + offsets[match.b][0], block_left + offsets[match.b + match.size - 1][1]))
    left, right = excerpt_span(text, min(pos[0] for pos in spans), max(pos[1] for pos in spans), table=False)
    if re.search(r"以上|上述|前述|其中一项", fact):
        previous = [match.end() for match in SENTENCE_END.finditer(text, block_left, left)]
        left = previous[-2] if len(previous) >= 2 else block_left
    return max(left, block_left), min(right, block_right)


def source_metadata(source):
    fields = {key: source[key] for key in SOURCE_FIELDS}
    fields["pdf_pages"] = list(source["pdf_pages"])
    label = source["article_id"] or source["section"] or source["section_id"]
    if source.get('source_format', 'pdf') != 'pdf':
        fields.update(source_format=source['source_format'], source_locators=source.get('source_locators', []))
    fields["reference"] = f'{source["source_file"]} · {source_location_label(source)} · {label}'
    return fields


def generate_citation(context, evidence_id, anchor, *, fact_text="", occurrence=None, evidence_kind=None):
    result = {"evidence_id": evidence_id, "anchor": anchor, "anchor_match": "not_found",
              "quote_completeness": "insufficient", "table_context_complete": None, "semantic_status": "needs_more_evidence"}
    source = context.get(evidence_id)
    if source is None:
        return {**result, "validation_status": "unknown_evidence", "semantic_status": "unsupported"}
    exact = occurrence is not None
    if exact and re.search(r"\.{2,}|…|⋯", anchor):
        return {**result, "anchor_match": "unmatched", "validation_status": "non_contiguous_anchor"}
    normalized, _ = normalize_with_offsets(anchor)
    if not normalized:
        return {**result, "anchor_match": "unmatched" if exact else "not_found",
                "validation_status": "unmatched" if exact else "not_found", "semantic_status": "unsupported"}
    locations = anchor_locations(source, normalized) if not exact else exact_locations(source, anchor, evidence_kind)
    if len(locations) != 1:
        return {**result, "anchor_match": "ambiguous" if locations else "unmatched" if exact else "not_found",
                "semantic_status": "needs_more_evidence" if locations else "unsupported",
                "validation_status": "ambiguous" if locations else "unmatched" if exact else "not_found"}
    if exact and (type(occurrence) is not int or occurrence != 1):
        return {**result, "validation_status": "invalid_occurrence"}
    field, page, text, start, end = locations[0]
    left, right = excerpt_span(text, start, end, table=source.get("chunk_kind") == "table", layout=field == "table_layout")
    table = source.get("chunk_kind") == "table"
    if not table and fact_text and not exact:
        left, right = expand_excerpt(text, start, end, fact_text)
    if exact and not table:
        boundaries = [0, len(text), *(match.start() for match in EXACT_BOUNDARY.finditer(text))]
        if any(start < boundary < end for boundary in boundaries):
            return {**result, "validation_status": "non_contiguous_anchor"}
        left, right = max(left, max(b for b in boundaries if b <= start)), min(right, min(b for b in boundaries if b >= end))
    table_complete = None
    verified = None
    region = None
    if table:
        row_left = text.rfind("\n", 0, start) + 1
        table_complete = left < row_left and not (len(source["pdf_pages"]) > 1 and source.get("table_cell_status") != "reconstructed")
        standalone_total = re.fullmatch(r"(?:总计|合计|总学分)\s*[:：]?\s*\d+\s*学分", text[left:right].strip())
        table_complete = table_complete or bool(standalone_total)
        region = verified_region(source, start, end, field, page)
        if region is not None:
            verified = region["table"]
            table_complete = None if region["kind"] == "text_annotation" else True
            table = region["kind"] != "text_annotation"
            left, right = region["start"], region["end"]
    completeness = "needs_review" if table and not table_complete else "complete_sentence" if not table else "row_and_header"
    metadata = source_metadata(source)
    if exact:
        wanted_table = evidence_kind == "structured_table_row"
        if (wanted_table and (not region or region["kind"] == "text_annotation")) or (
            not wanted_table and table):
            return {**result, "validation_status": "wrong_evidence_kind"}
    verified_pages = [region["region"]["pdf_page"]] if region else None
    if verified_pages:
        metadata["reference"] = source_metadata({**source, "pdf_pages": verified_pages})["reference"]
    return {**result, **metadata, "chunk_id": source["chunk_id"],
            "anchor_match": "unique", "quote_completeness": completeness, "table_context_complete": table_complete,
            "structured_evidence": verified,
            **({"selector_kind": evidence_kind, "anchor_occurrence": occurrence,
                "source_text_sha256": sha256(text.encode("utf-8")).hexdigest(),
                "structured_table_row": structured_row(region) if table and region else None} if exact else {}),
            "evidence_kind": region["kind"] if region else "table_unstructured" if table else "text",
            "verified_pdf_pages": verified_pages,
            "validation_status": "valid", "quote_source": field, "quote_pdf_page": page,
            "quote": text[left:right], "quote_start": left, "quote_end": right,
            "anchor_start": start, "anchor_end": end}


def exact_locations(source, anchor, kind):
    fields = [("text", None, source["text"])]
    if kind == "structured_table_row" and source.get("chunk_kind") == "table":
        fields.extend(("table_layout", row["pdf_page"], row["text"]) for row in source.get("table_layout", [])
                      if row["pdf_page"] in source["pdf_pages"])
    for field, page, text in fields:
        matches = [(field, page, text, m.start(), m.start()+len(anchor))
                   for m in re.finditer(f"(?={re.escape(anchor)})", text)]
        if matches:
            if field == "text":
                return matches
            # Layout may span multiple physical pages. Collect every occurrence in that layer.
            return [(f, p, t, m.start(), m.start()+len(anchor)) for f, p, t in fields[1:]
                    for m in re.finditer(f"(?={re.escape(anchor)})", t)]
    return []


def structured_row(region):
    row, table = region["region"], region["table"]
    total_row = region["kind"] == "table_total"
    row_name = row.get("row_name") or row.get("category_name") or "总学分"
    column = row.get("total_column")
    if total_row:
        columns = {item["total_column"] for item in table["category_records"]}
        column = next(iter(columns)) if len(columns) == 1 else None
    cells = row.get("cells", [{"role": "total", "credits": row["credits"], "column": column}]) if total_row else row["cells"]
    credits = row.get("credits", row.get("total_credits"))
    return {"record_id": table["selected_record_ids"][0], "record_sha256": table["record_sha256"],
            "pdf_page": row["pdf_page"], "header_pdf_page": table["header_pdf_page"], "headers": table["headers"],
            "row_name": row_name, "cells": cells, "table_id": table["record_id"], "physical_page": row["pdf_page"],
            "row_header": row_name, "parent_category": row.get("parent_category"), "total_row": total_row,
            "credit_cells": [{"column_header": header["label"], "column": column, "cell_value": credits, "unit": "学分"}
                             for header in table["headers"] if header["column"] == column and type(credits) is int],
            "source_fingerprint": {"pdf_sha256": table["source_pdf_sha256"],
                                   "chunk_sha256": table.get("source_chunk_sha256"),
                                   "table_sha256": table["record_sha256"]}}


def citation_matches_source(item, source):
    if item["chunk_id"] != source["chunk_id"] or any(item[key] != source[key] for key in SOURCE_FIELDS):
        return False
    if source.get('source_format', 'pdf') != 'pdf':
        from .source_locations import selected_locators
        if (item.get('source_format') != source['source_format'] or not item.get('source_locators')
                or item['source_locators'] != selected_locators(source, item['quote_start'], item['quote_end'])):
            return False
    if item["quote_source"] == "text":
        texts = [source["text"]] if item["quote_pdf_page"] is None else []
    elif item["quote_source"] == "table_layout" and source.get("chunk_kind") == "table":
        texts = [page["text"] for page in source.get("table_layout", [])
                 if page["pdf_page"] == item["quote_pdf_page"] and page["pdf_page"] in source["pdf_pages"]]
    else:
        return False
    left, right = item["quote_start"], item["quote_end"]
    start, end = item["anchor_start"], item["anchor_end"]
    anchor = normalize_with_offsets(item["anchor"])[0]
    return bool(anchor) and any(0 <= left <= start < end <= right <= len(text) and text[left:right] == item["quote"]
               and (text[start:end] == item["anchor"] and sha256(text.encode("utf-8")).hexdigest() == item["source_text_sha256"]
                    if "anchor_occurrence" in item else normalize_with_offsets(text[start:end])[0] == anchor) for text in texts)
