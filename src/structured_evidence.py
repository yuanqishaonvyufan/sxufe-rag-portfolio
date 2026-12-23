"""Read build-time verified tables; query answering never asks a reviewer to approve them."""

import hashlib
import json
import re
from pathlib import Path
from .credit_evidence import verified_extensions

ROOT = Path(__file__).resolve().parents[1]
VERIFIED_TABLES = ROOT / "knowledge_base/structured_evidence"


def compact(text):
    return re.sub(r"\s+", "", text)


def text_digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def layout_digest(layout, *, text_only=False):
    if text_only:
        layout = [{"pdf_page": page["pdf_page"], "text": page["text"]} for page in layout]
    return text_digest(json.dumps(layout, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def row_matches_source(row, source):
    quote = source["text"][row["source_start"]:row["source_end"]]
    if quote != row["source_quote"] or row["pdf_page"] not in source["pdf_pages"]:
        return False
    normalized = compact(quote)
    items = row["allocations"]
    layout = next(page["text"] for page in source.get("table_layout", []) if page["pdf_page"] == row["pdf_page"])
    cells = {cell["cell_id"]: cell for cell in row["cells"]}
    expected = "；".join(f'{item["label"]}{item["credits"]}学分' for item in items)
    return (bool(items) and row["row_name"] in normalized
            and layout[row["layout_source_start"]:row["layout_source_end"]] == row["layout_source_quote"]
            and cells["category"]["text"] == row["row_name"]
            and compact(cells["description"]["text"]) == compact(expected)
            and all(type(item["credits"]) is int and item["credits"] > 0 and item["unit"] == "学分"
                    and compact(f'{item["label"]}{item["credits"]}学分') in normalized for item in items)
            and sum(item["credits"] for item in items) == row["total_credits"]
            and normalized.endswith(f'{row["total_credits"]}学分')
            and row["cells"][-1]["column"] == row["total_column"]
            and row["cells"][-1]["text"] == f'{row["total_credits"]}学分')


def load_verified_table(source):
    """Fail closed for this source only. An unrelated question does not read this registry."""
    if source.get("chunk_kind") != "table" or not re.fullmatch(r"[0-9a-f]{64}", source.get("chunk_id", "")):
        return None
    current = VERIFIED_TABLES / f'{source["chunk_id"]}_v2.json'
    path = current if current.exists() else VERIFIED_TABLES / f'{source["chunk_id"]}.json'
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        pdf = ROOT / "data/raw" / source["source_file"]
        if Path(source["source_file"]).name != source["source_file"]:
            return None
        valid = (record["schema_version"] in {"structured-table-v1.0.0", "structured-table-v2.0.0"} and record["verification"]["status"] == "verified"
                 and record["transcription_type"] == "verified_structured_transcription" and bool(record["rows"])
                 and record["source_chunk_id"] == source["chunk_id"] and record["source_file"] == source["source_file"]
                 and record["pdf_pages"] == source["pdf_pages"]
                 and hashlib.sha256(pdf.read_bytes()).hexdigest() == record["source_pdf_sha256"]
                 and text_digest(source["text"]) == record["source_text_sha256"]
                 and layout_digest(source.get("table_layout", []), text_only=True) == record["source_layout_text_sha256"]
                 and (not any("char_start" in page for page in source.get("table_layout", []))
                      or layout_digest(source["table_layout"]) == record["source_layout_sha256"])
                 and record["header_pdf_page"] in source["pdf_pages"]
                 and all(compact(header["label"]) in compact(source["text"]) for header in record["headers"])
                 and all(row_matches_source(row, source) for row in record["rows"]))
        if valid and record["schema_version"] == "structured-table-v2.0.0":
            valid = verified_extensions(record, source, ROOT)
        if not valid:
            return None
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration):
        return None
    extensions = {key: record[key] for key in ("source_chunk_sha256", "category_records", "annotations", "total_record") if key in record}
    return {"record_id": path.stem, "record_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), **extensions,
            "schema_version": record["schema_version"], "transcription_type": record["transcription_type"],
            "source_pdf_sha256": record["source_pdf_sha256"], "source_chunk_id": record["source_chunk_id"],
            "pdf_pages": record["pdf_pages"], "header_pdf_page": record["header_pdf_page"],
            "headers": record["headers"], "rows": record["rows"]}


def verified_region(source, start, end, field, page):
    """Return only the bound region containing this anchor; never trust model metadata."""
    table = load_verified_table(source)
    if table is None:
        return None
    if field == "text":
        for name in ("annotations", "category_records", "rows"):
            for region in table.get(name, []):
                if region["source_start"] <= start < end <= region["source_end"]:
                    rid = region.get("record_id", region.get("row_id"))
                    kind = "text_annotation" if name == "annotations" else "table_category_total" if name == "category_records" else "table_row"
                    # The practice category's full data row is needed for its component allocations.
                    row = next((row for row in table["rows"] if row["row_name"] == region.get("category_name")), None)
                    if row is not None:
                        region, rid, kind = row, row["row_id"], "table_row"
                    return {"table": {**table, "selected_record_ids": [rid]}, "region": region,
                            "start": region["source_start"], "end": region["source_end"], "kind": kind}
        total = table.get("total_record")
        if total and total["source_start"] <= start < end <= total["source_end"]:
            return {"table": {**table, "selected_record_ids": [total["record_id"]]}, "region": total,
                    "start": total["source_start"], "end": total["source_end"], "kind": "table_total"}
    if field == "table_layout":
        for row in table["rows"]:
            if page == row["pdf_page"] and row["layout_source_start"] <= start < end <= row["layout_source_end"]:
                return {"table": {**table, "selected_record_ids": [row["row_id"]]}, "region": row,
                        "start": row["layout_source_start"], "end": row["layout_source_end"], "kind": "table_row"}
    return None


def context_table(table):
    """Model-facing verified relations; full offsets/audit stay on disk for local validation."""
    fields = ("record_id", "record_sha256", "schema_version", "transcription_type", "source_pdf_sha256",
              "source_chunk_id", "source_chunk_sha256", "pdf_pages", "header_pdf_page", "headers")
    result = {key: table[key] for key in fields if key in table}
    result["rows"] = [{key: row[key] for key in ("row_id", "row_name", "pdf_page", "allocations", "total_credits", "total_column")}
                      for row in table["rows"]]
    if "category_records" in table:
        result["category_records"] = [{key: row[key] for key in ("record_id", "category_name", "parent_category", "credits", "unit", "pdf_page", "total_column")}
                                      for row in table["category_records"]]
        result["annotations"] = [{key: note[key] for key in ("record_id", "record_type", "pdf_page", "source_quote")}
                                 for note in table["annotations"]]
    return result
