"""Bind visually transcribed category totals and prose notes to frozen source spans."""

import hashlib
import json
import re


def chunk_digest(chunk):
    data = json.dumps(chunk, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def compact(value):
    return re.sub(r"\s+", "", value)


def span_matches(record, text, prefix="source"):
    start, end = record[f"{prefix}_start"], record[f"{prefix}_end"]
    return (type(start) is int and type(end) is int and 0 <= start < end <= len(text)
            and text[start:end] == record[f"{prefix}_quote"])


def source_page_map(original, root, cache_sha256):
    """Read saved page spans only; do not reparse or rechunk the PDF."""
    path = root/"data/processed/pages"/f'{original["source_sha256"]}.jsonl'
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != cache_sha256:
        raise ValueError("Saved page fingerprint mismatch")
    pages = {page["pdf_page"]: page for line in data.decode("utf8").splitlines() if (page := json.loads(line))}
    ranges, pieces, offset = [], [], 0
    for span in original["source_spans"]:
        page = pages[span["pdf_page"]]
        if page["source_sha256"] != original["source_sha256"] or page["source_file"] != original["source_file"]:
            raise ValueError("Saved page identity mismatch")
        text = page["text"][span["char_start"]:span["char_end"]].strip()
        pieces.append(text)
        ranges.append((offset, offset+len(text), span["pdf_page"]))
        offset += len(text)+1
    if "\n".join(pieces) != original["text"]:
        raise ValueError("Saved page spans do not reconstruct frozen Chunk")
    return ranges


def pages_for(ranges, start, end):
    return sorted({page for left, right, page in ranges if start < right and left < end})


def categories_match(record, source):
    rows, text = record["category_records"], source["text"]
    if not rows or len({row["category_name"] for row in rows}) != len(rows):
        return False
    for index, row in enumerate(rows):
        next_start = rows[index+1]["label_start"] if index+1 < len(rows) else record["total_record"]["source_start"]
        if not (span_matches(row, text) and span_matches(row, text, "label") and span_matches(row, text, "credit")
                and row["source_start"] == row["label_start"] < row["label_end"] <= row["credit_start"]
                and row["source_end"] == row["credit_end"] <= row["group_end"] == next_start
                and compact(row["label_quote"]) == row["category_name"]
                and compact(row["credit_quote"]) == f'{row["credits"]}学分'
                and type(row["credits"]) is int and row["credits"] > 0 and row["unit"] == "学分"
                and row["logical_category_row_index"] == index+1
                and row["header_pdf_page"] == record["header_pdf_page"]
                and row["pdf_page"] in row["category_content_pdf_pages"]
                and set(row["category_content_pdf_pages"]) <= set(source["pdf_pages"])
                and row["header_label"] == "学分分配" and row["total_column"] == 7
                and any(h["label"] == row["header_label"] and h["column"] == row["total_column"] for h in record["headers"])):
            return False
        # A total cell must belong to its own category group, not just occur somewhere in the table.
        practice = next((item for item in record["rows"] if item["row_name"] == row["category_name"]), None)
        if practice:
            if practice["total_credits"] != row["credits"] or practice["source_end"] != row["credit_end"]:
                return False
        else:
            cell = re.search(r"\d+\s*学\s*分", text[row["label_end"]:row["group_end"]])
            if cell is None or row["label_end"]+cell.start() != row["credit_start"] or row["label_end"]+cell.end() != row["credit_end"]:
                return False
        cells = row["cells"]
        if (len(cells) != 2 or cells[0]["role"] != "category" or cells[0]["text"] != row["category_name"]
                or cells[1] != {"role": "category_total", "column": 7, "text": row["credit_quote"], "credits": row["credits"]}):
            return False
        if row["parent_category"]:
            parent = row["parent_cell"]
            if not (text[parent["source_start"]:parent["source_end"]] == parent["text"] == row["parent_category"]
                    and parent["column"] == 0 and cells[0]["column"] == 1
                    and parent["source_end"] <= row["label_start"] and parent["pdf_page"] in source["pdf_pages"]):
                return False
    total = record["total_record"]
    return (span_matches(total, text) and compact(total["source_quote"]) == f'总学分{total["credits"]}学分'
            and sum(row["credits"] for row in rows) == total["credits"] and total["pdf_page"] in source["pdf_pages"])


def verified_extensions(record, source, root):
    original = next(json.loads(line) for line in (root/"knowledge_base/chunks.jsonl").read_text(encoding="utf8").splitlines()
                    if json.loads(line)["chunk_id"] == source["chunk_id"])
    if (chunk_digest(original) != record["source_chunk_sha256"] or original["source_sha256"] != record["source_pdf_sha256"]
            or any(source[key] != original[key] for key in original.keys() & source.keys() if key != "table_layout")):
        return False
    ranges = source_page_map(original, root, record["source_page_cache_sha256"])
    total = record["total_record"]
    if pages_for(ranges, total["source_start"], total["source_end"]) != [total["pdf_page"]]:
        return False
    provenance = ("source_chunk_id", "source_chunk_sha256", "source_pdf_sha256", "source_file")
    if any(any(row[key] != record[key] for key in provenance) for row in [*record["category_records"], *record["annotations"]]):
        return False
    if any(pages_for(ranges, row["label_start"], row["label_end"]) != [row["pdf_page"]]
           or pages_for(ranges, row["credit_start"], row["credit_end"]) != [row["pdf_page"]]
           or pages_for(ranges, row["source_start"], row["group_end"]) != row["category_content_pdf_pages"]
           for row in record["category_records"]):
        return False
    return categories_match(record, source) and all(
        note["record_type"] == "text_annotation" and span_matches(note, source["text"])
        and pages_for(ranges, note["source_start"], note["source_end"]) == [note["pdf_page"]]
        and note["source_quote"].startswith("注：")
        for note in record["annotations"])
