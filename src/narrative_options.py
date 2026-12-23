"""Derive source-backed short phrases from this request's evidence, never from gold."""

import re
from .evidence_answer import bind_evidence_id
from .fact_support import source_units, source_quote
from .fact_calibration import clause_variants
from .narrative_qa import validate_statement


def clean_prose(text):
    return re.sub(r"\s+", "", text).strip("。；，,; ") + "。"


def verified_options(context, question, *, byte_limit=4500):
    options, seen = [], set()
    for eid in context:
        passages, error = bind_evidence_id(eid, context)
        if error:
            continue
        citations = [p["citation"] for p in passages]
        for cite in citations:
            table = context[eid].get("chunk_kind") == "table" and bool(cite.get("structured_table_row"))
            candidates = [] if table else list(source_units(cite, lambda s: s))
            if not table:
                candidates.extend(clause_variants(source_quote(cite)))
            row = cite.get("structured_table_row")
            if row:
                for cell in row.get("credit_cells", []):
                    if cell["unit"] == "学分":
                        candidates.insert(0, f'{row["row_header"]}学分分配为{cell["cell_value"]}学分')
                        if row["total_row"]:
                            candidates.insert(0, f'{row["row_header"]}为{cell["cell_value"]}学分')
            for candidate in candidates:
                text = clean_prose(candidate)
                if len(text) < 5 or len(text) > 500 or (eid, text) in seen:
                    continue
                _, errors = validate_statement(text, citations, context)
                if errors:
                    continue
                seen.add((eid, text))
                shared = len(set(question) & set(text))
                options.append((not bool(row and row["total_row"]), -shared, len(text), eid, text))
    selected, total = [], 0
    for _, _, _, eid, text in sorted(options):
        size = len(text.encode("utf8")) + 55
        if total + size <= byte_limit:
            selected.append({"text": text, "evidence_ids": [eid]})
            total += size
    return selected
