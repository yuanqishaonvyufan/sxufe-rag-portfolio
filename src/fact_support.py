"""Conservative automatic support by complete source clauses or verified table cells.

No similarity threshold is treated as entailment. Unproven paraphrases are refused,
while a supported fact never waits for a human review callback.
"""

import re
from datetime import date
from pathlib import PureWindowsPath
from .fact_calibration import calibrated_support

SOURCE_TITLE = re.compile(
    r"^(?:根据)?《([^》]+)》(?:[（(]([^）)]+)[）)])?"
    r"(第[一二三四五六七八九十百0-9]+条|附表\s*\d+)?(?:规定|显示|指出)[，,]?"
)
CALIBRATED_TITLE = re.compile(SOURCE_TITLE.pattern.replace("(?:规定|显示|指出)", "(?:正文)?(?:规定|显示|指出)"))


def title_matches(prefix, citation):
    title = PureWindowsPath(citation["source_file"]).stem.split("_")[0]
    return (prefix[1] == title and (not prefix[2] or prefix[2] == citation.get("policy_version"))
            and source_reference_matches(prefix[3], citation))


def strip_attribution(text, citations, *, calibrated=False):
    text = re.sub(r"^原文规定[，,]?", "", text)
    if all("培养方案" in item["source_file"] for item in citations):
        text = re.sub(r"^(?:根据培养方案[，,]|培养方案规定[，,]?|课程设置表中[，,])", "", text)
    for item in citations:
        # Strip a full title only when it is the cited source's exact title, with bound version/article.
        prefix = (CALIBRATED_TITLE if calibrated else SOURCE_TITLE).match(text)
        if prefix and title_matches(prefix, item):
            text = text[prefix.end():]
        for year in re.findall(r"20\d{2}", str(item.get("policy_version") or "")):
            text = re.sub(rf"^(?:根据)?{year}年管理办法(?:规定)?[，,]?", "", text)
    return text


def source_reference_matches(reference, citation):
    if not reference or reference == citation.get("article_id"):
        return True
    if reference.startswith("附表") and citation.get("structured_evidence"):
        section = (citation.get("section") or "").rstrip("：:")
        return re.sub(r"\s+", "", reference) == re.sub(r"\s+", "", section)
    return False


def source_quote(citation):
    quote = citation["quote"]
    if citation.get("evidence_kind") == "text_annotation":
        quote = re.sub(r"^注[：:]", "", quote)
    article = citation.get("article_id")
    if article and quote.startswith(article):
        quote = quote[len(article):].removeprefix("规定")
    for heading in (citation.get("chapter"), citation.get("section")):
        if heading and quote.startswith(heading + "\n"):
            quote = quote[len(heading):].lstrip()
    quote = re.sub(r"^本办法", "", quote)
    return quote


def source_units(citation, key):
    quote = source_quote(citation)
    units = []
    for sentence in re.split(r"[。！？；!?]", quote):
        if not sentence.strip():
            continue
        units.append(key(sentence))
        # A comma cannot discard a condition applying to the following proposition.
        if not re.search(r"如果|若|只有|仅限|当.+时|期间[，,]|(?:完成|结束|期满|合格|通过|提交).{0,6}后[，,]|对于|凡是", sentence):
            units.extend(key(part) for part in re.split(r"[，,]", sentence) if part.strip())
    return {unit for unit in units if unit}


def table_units(table, key):
    units = set()
    for row in table["rows"]:
        if "selected_record_ids" in table and row["row_id"] not in table["selected_record_ids"]:
            continue
        units.add(key(f'{row["row_name"]}合计{row["total_credits"]}学分'))
        units.add(key(f'{row["row_name"]}计{row["total_credits"]}学分'))
        units.update(key(f'{item["label"]}计{item["credits"]}学分') for item in row["allocations"])
    return units


def structured_support(part, citations, key):
    """Match complete label/value bindings, retaining parent-category scope."""
    bank, parents = {}, {}
    for citation in citations:
        table = citation.get("structured_evidence")
        if not table or citation.get("evidence_kind") == "text_annotation":
            continue
        eid = citation["evidence_id"]
        for value in table_units(table, key):
            bank.setdefault(value, set()).add(eid)
        for row in table.get("category_records", []):
            if row["record_id"] not in table.get("selected_record_ids", []):
                continue
            value = key(f'{row["category_name"]}{row["credits"]}学分')
            bank.setdefault(value, set()).add(eid)
            parents[value] = row["parent_category"]
    # These are syntax alternatives for explicit numeric cell bindings, not semantic similarity.
    scope = None
    values = []
    for cell in re.split(r"[，,、]|其中|包括", part):
        cell = cell.strip()
        if not cell:
            continue
        normalized = key(cell)
        normalized = re.sub(r"共(?=#)", "合计", normalized)
        normalized = re.sub(r"分配(?=#)", "", normalized)
        group = re.match(r"^(.+?)中(.+#.+)$", normalized)
        if group:
            scope, normalized = group.groups()
        if normalized not in bank or (scope is not None and parents.get(normalized) != scope):
            return set()
        values.extend(bank[normalized])
    return set(values)


def metadata_support(part, citation, key):
    if citation.get("section") == "落款" and citation.get("issue_date"):
        try:
            issued = date.fromisoformat(citation["issue_date"])
        except ValueError:
            return False
        literal = f"{issued.year}年{issued.month}月{issued.day}日"
        if key(literal) in key(citation["quote"]):
            return key(part) in {key(f"通知落款为{literal}"), key(f"通知落款日期为{literal}")}
    membership = re.fullmatch(r"申请材料一节列出(.+)", part)
    return bool(membership and "申请材料" in (citation.get("section") or "")
                and len(membership[1]) >= 6 and key(membership[1]) in key(citation["quote"]))


def automatic_support(text, citations, key, *, calibrated=False):
    title = (CALIBRATED_TITLE if calibrated else SOURCE_TITLE).match(re.sub(r"^原文规定[，,]?", "", text))
    if title:
        citations = [item for item in citations if title_matches(title, item)]
    if not citations:
        return {"status": "needs_more_evidence", "used_evidence_ids": [], "methods": []}
    fact = strip_attribution(text, citations, calibrated=calibrated)
    if calibrated:
        proof = calibrated_support(fact, citations, key, source_quote)
        if proof["status"] == "supported":
            return proof
    parts = [part.strip() for part in re.split(r"[。！？；!?]", fact) if part.strip()]
    used, methods = set(), set()
    for part in parts:
        supported = False
        for citation in citations:
            if key(part) in source_units(citation, key):
                if not reference_scope_preserved(part, fact, source_quote(citation), key):
                    continue
                used.add(citation["evidence_id"])
                methods.add("complete_source_clause")
                supported = True
            elif metadata_support(part, citation, key):
                used.add(citation["evidence_id"])
                methods.add("source_bound_metadata_or_list_membership")
                supported = True
        if supported:
            continue
        # Commas/其中 may connect independently verified cells, never implicit row splits.
        cell_ids = structured_support(part, citations, key)
        if cell_ids:
            used.update(cell_ids)
            methods.add("verified_structured_cells")
            supported = True
        if not supported:
            if calibrated:
                proof = calibrated_support(part, citations, key, source_quote)
                if proof["status"] == "supported":
                    methods.update(proof["methods"])
                    used.update(proof["used_evidence_ids"])
                    continue
            return {"status": "needs_more_evidence", "used_evidence_ids": [], "methods": []}
    return {"status": "supported" if parts else "needs_more_evidence", "used_evidence_ids": sorted(used), "methods": sorted(methods)}


def reference_scope_preserved(part, fact, quote, key):
    """A deictic reward clause cannot stand for an unspecified set of activities."""
    sentences = [value.strip() for value in quote.split("。") if value.strip()]
    for index, sentence in enumerate(sentences):
        if "其中一项" not in sentence or key(part) not in {key(sentence), *(key(x) for x in re.split(r"[，,]", sentence))}:
            continue
        if index == 0 or key(sentences[index-1]) not in key(fact):
            return False
    return True
