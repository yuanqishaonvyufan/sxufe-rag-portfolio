"""Verify complete scoped claims and selected credit cells without fuzzy matching."""

import re
from collections import defaultdict
from pathlib import PureWindowsPath

SCOPE_FIELDS = ("source_file", "policy_version", "applicable_cohort", "effective_status")


def policy_scope(source):
    return tuple(source.get(field) for field in SCOPE_FIELDS)


def plan_identity(citation, context):
    title = PureWindowsPath(citation["source_file"]).stem
    match = re.fullmatch(r"([^（）()]+?)(硕士|博士)研究生培养方案(?:[（(][^）)]+[）)])?", title)
    if not match:
        return None
    # Resolve the document's self-reference using its own title evidence in the same policy scope.
    scope = policy_scope(citation)
    if any(policy_scope(item) == scope and item["text"].strip() == title for item in context.values()):
        return match[1], match[2]
    return None


def plan_clause_variants(citation, quote, context):
    identity = plan_identity(citation, context)
    if not identity:
        return
    subject, degree = identity
    quote = re.sub(r"\s+", "", quote).strip("。")
    if quote.startswith("本专业学位旨在培养"):
        yield subject + degree + "专业学位" + quote.removeprefix("本专业学位")
    duration = re.fullmatch(r"专业学位研究生(基本学制为.+?年)[，,](可以在.+?年内完成学业)", quote)
    if duration:
        stem = subject + "专业学位研究生"
        yield stem + quote.removeprefix("专业学位研究生")
        yield stem + duration[1]
        yield stem + duration[2]


def selected_credit_cell(fact, citation, context, key):
    row = citation.get("structured_table_row")
    if not row or citation["evidence_kind"] not in {"table_category_total", "table_total"}:
        return False
    header = row["row_header"]
    for cell in row["credit_cells"]:
        if cell["column_header"] != "学分分配" or cell["unit"] != "学分":
            continue
        value = f'{cell["cell_value"]}学分'
        if row["total_row"]:
            identity = plan_identity(citation, context)
            if identity:
                subject, degree = identity
                if key(fact) == key(f"{subject}{degree}研究生{header}为{value}"):
                    return True
        elif row["parent_category"] and key(fact) == key(f'{row["parent_category"]}中{header}学分分配为{value}'):
            return True
    return False


def practice_roles(fact, citations, context, source_quote, key):
    """Join the two roles only within the same policy, section and named activity."""
    by_section = defaultdict(list)
    for index, citation in enumerate(citations):
        identity = plan_identity(citation, context)
        if identity and re.search(r"(?:^|\.)专业实习$", citation.get("section") or ""):
            by_section[(policy_scope(citation), citation.get("section_id"), identity)].append((index, citation))
    for (_, _, (subject, degree)), group in by_section.items():
        guidance, assessment = {}, {}
        for index, citation in group:
            quote = re.sub(r"\s+", "", source_quote(citation))
            guide = re.search(r"在读期间[，,]实习时间[^，,。]+[，,]采用[^，,。]+[，,]"
                              r"实习活动在([^，,。]+)的?指导下完成[。]?$", quote)
            assess = re.search(r"[，,]([^，,。]+)负责专业实习考核[，,]成绩合格者获得", quote)
            if guide:
                guidance[guide[1].removesuffix("的")] = index
            if assess:
                assessment[assess[1]] = index
        for guide, guide_index in guidance.items():
            for assessor, assessor_index in assessment.items():
                form = f"{subject}{degree}在读期间，专业实习活动在{guide}的指导下完成，由{assessor}负责专业实习考核"
                if key(fact) == key(form):
                    return sorted({guide_index, assessor_index})
    return []


def scoped_support(fact, citations, context, key, source_quote):
    for index, citation in enumerate(citations):
        variants = plan_clause_variants(citation, source_quote(citation), context)
        if any(key(form) == key(fact) for form in variants):
            return [index], "policy_scoped_clause"
        if selected_credit_cell(fact, citation, context, key):
            return [index], "verified_credit_cell"
    indexes = practice_roles(fact, citations, context, source_quote, key)
    return indexes, "complementary_policy_clauses"
