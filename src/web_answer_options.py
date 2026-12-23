"""Produce answer options using source spans and verified table cells."""

import re
from collections import defaultdict

from .citation_validator import NUMBER, numeric_value
from .fact_support import source_quote
from .grounded_answer import source_conflicts
from .narrative_options import verified_options
from .narrative_qa import bound_citations, validate_statement
from .web_course_evidence import course_passages


def compact(text):
    return re.sub(r"\s+", lambda m: " " if (m.start() and m.end() < len(text)
                  and text[m.start() - 1].isascii() and text[m.end()].isascii()
                  and text[m.start() - 1].isalpha() and text[m.end()].isalpha()) else "", text)


def option_key(text):
    return re.sub(r"\s+", "", text).rstrip("。！？.!?")


def statement_key(text):
    # Labels organize prose, but do not change the identified source or proposition.
    return option_key(re.sub(r"^(?:申请资格|申请材料|补贴标准|通知落款日期|学院报送时间节点)[：:]\s*", "", text.strip()))


def prose_spacing(text):
    return re.sub(r"(?<=[\u4e00-\u9fff])([2-9][.．](?=[\u4e00-\u9fff]))", r"；\1", text) if re.match(r"^1[.．]", text) else text


def required_practice_spans(text):
    minimum = re.search(r"至少完成\d+个?学分。", text)
    if minimum and minimum.end() < 500:
        span = text[:minimum.end()]
        if re.search(r"参赛|竞赛", span) and re.search(r"学分", span):
            yield "案例教学计分", span
        elif re.search(r"科研项目|实践基地课题", span):
            yield "创新创业计分", span
    organization = re.search(r"专业实践可采用[^。]+方式进行[^。]+必须保证[^。]+。", text)
    if organization:
        yield "实践组织方式", organization[0]
    examination = re.search(r"专业学位研究生[^。]+应向所在学院提交[^。]+。.*?成绩以[^。]+。", text)
    if examination and re.search(r"创业或社会实践", examination[0]):
        yield "不同实践活动的考核范围", examination[0]


PROPOSAL_SCHEDULE_ASPECT = "开题完成时间"
PROPOSAL_WINDOW = re.compile(rf"第(?P<term>{NUMBER})学期(?:的)?(?:开学|开始)后"
                             rf"(?P<value>{NUMBER})(?:个)?(?P<unit>月|周|天|日)内")


PROPOSAL_STAGE_DURATION = re.compile(rf"(提问|汇报|陈述)[^。；，,]{{0,12}}?(?P<minutes>{NUMBER})分钟")
PROPOSAL_FULL_DURATION = re.compile(rf"答辩(?:时间|时长)(?:一般|通常)?(?:为|是)?{NUMBER}分钟")


def proposal_stage_durations(text):
    return {(match[1], numeric_value(match["minutes"])) for match in PROPOSAL_STAGE_DURATION.finditer(compact(text))}


def misstates_proposal_duration(text, citations):
    asked_stages = proposal_stage_durations(text)
    if not asked_stages:
        return False
    quotes = [compact(citation["quote"]) for citation in citations]
    if not any("开题" in quote and PROPOSAL_FULL_DURATION.search(quote) for quote in quotes):
        return False
    supported = set().union(*(proposal_stage_durations(quote) for quote in quotes))
    return bool(asked_stages - supported)


def proposal_schedule_key(text):
    match = PROPOSAL_WINDOW.search(compact(text))
    if match is None:
        return None
    return numeric_value(match["term"]), numeric_value(match["value"]), match["unit"]


def proposal_schedule_qualified(text):
    normalized = compact(text)
    match = PROPOSAL_WINDOW.search(normalized)
    if match is None:
        return False
    prefix = re.split(r"[。；，,！？!?]", normalized[:match.start()])[-1]
    return bool(re.search(r"一般|通常|原则上", prefix))


def required_proposal_spans(text):
    for sentence in re.split(r"(?<=。)", text):
        opening = re.search(r"(?:学位(?:（毕业）)?论文|毕业论文)?开题(?=采用|一般|通常|安排|工作|应)", sentence)
        if opening and proposal_schedule_key(sentence[opening.start():]):
            yield PROPOSAL_SCHEDULE_ASPECT, sentence[opening.start():]


def supplemental_spans(text):
    for start, stop in ((r"开题报告内容包括[：:]", r"研究生本人"),
                        (r"我校\s*\d{4}\s*届", r"同时符合")):
        span = re.search(start + r".*?(?=" + stop + r")", text, re.S)
        if span:
            yield compact(span[0])
    complete = compact(text)
    if complete.startswith("（一）") and 50 < len(complete) <= 850:
        yield complete
    timeline = re.search(r"各学院于\d+月\d+日.*?\d+月\d+日前[^。]+。\d+月\d+日前[^。]+。", complete)
    if timeline:
        yield timeline[0]
    for _, span in required_practice_spans(complete):
        yield span


def table_options(citations):
    def is_total_or_note(cite):
        return bool((cite.get("structured_table_row") or {}).get("total_row") or cite.get("evidence_kind") == "text_annotation")

    for cite in sorted(citations, key=lambda cite: not is_total_or_note(cite)):
        if cite.get("evidence_kind") == "text_annotation":
            yield compact(source_quote(cite)), [cite]
        row = cite.get("structured_table_row")
        if not row:
            continue
        for cell in row["credit_cells"]:
            if cell["unit"] != "学分":
                continue
            label, value = row["row_header"], cell["cell_value"]
            suffix = "为" if row["total_row"] else "学分分配为"
            yield f"{label}{suffix}{value}学分。", [cite]
        table = cite.get("structured_evidence") or {}
        practice = next((r for r in table.get("rows", []) if r["row_id"] == row["record_id"]), None)
        if practice and practice["allocations"]:
            detail = "、".join(f'{a["label"]}{a["credits"]}学分' for a in practice["allocations"])
            yield f'{row["row_header"]}包括{detail}。', [cite]


def answer_options(context, question):
    sections = defaultdict(list)
    bound = {eid: bound_citations([eid], context)[0] for eid in context}
    for eid, source in context.items():
        citations = bound[eid]
        if not citations or any(source_conflicts(cite, context) for cite in citations):
            continue
        if source.get("chunk_kind") == "table":
            sections[eid].extend(course_passages(source))
            sections[eid].extend(table_options(citations))
        else:
            if (source.get("section_id") or "").startswith("school_notice:"):
                # A notice heading may contain the date or venue on its first line.
                original = compact(citations[0]["quote"])
                sections[eid].extend((span, citations) for span in re.split(r"(?<=。)", original)
                                     if 8 <= len(span) <= 560 and span.endswith("。"))
            quote = source_quote(citations[0])
            sections[eid].extend((span, citations) for span in supplemental_spans(quote))
            for _, span in required_proposal_spans(compact(quote)):
                used, errors = validate_statement(span, citations, context)
                if not errors:
                    sections[eid].append((span, used))
            for span in re.split(r"(?<=。)", compact(quote)):
                if 12 <= len(span) <= 560 and not span.endswith((":", "：")):
                    used, errors = validate_statement(span, citations, context)
                    if not errors:
                        sections[eid].append((span, used))
    for item in verified_options(context, question, byte_limit=14000):
        eid = item["evidence_ids"][0]
        used, errors = validate_statement(item["text"], bound[eid], context)
        if not errors:
            sections[eid].append((item["text"], used))
    options = {}
    # Round robin gives late retrieved chunks a chance even under the input budget.
    max_size = max((len(items) for items in sections.values()), default=0)
    seen = set()
    required = {(eid, span): aspect for eid, citations in bound.items() if citations
                for extract in (required_practice_spans, required_proposal_spans)
                for aspect, span in extract(compact(source_quote(citations[0])))}
    for index in range(max_size):
        for eid, items in sections.items():
            if index >= len(items):
                continue
            phrase, citations = items[index]
            if (not citations or (eid, phrase) in seen
                    or re.fullmatch(r"(?:至少|最多|合计)?(?:完成|获得|计)?\d+个?学分[。.]?", phrase)):
                continue
            seen.add((eid, phrase))
            row = citations[0].get("structured_table_row") or {}
            aspect = required.get((eid, phrase))
            if not aspect and phrase.startswith(row.get("row_header", "") + "学分分配为") and row.get("credit_cells"):
                if citations[0].get("evidence_kind") in {"table_category_total", "table_row"}:
                    aspect = "课程及实践类别学分分配"
            options[f"O{len(options)+1:02}"] = {"text": prose_spacing(phrase), "citations": citations,
                                                 "required_aspect": aspect}
    return options
