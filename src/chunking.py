"""针对首批三类文档的结构边界；不按字符数切断业务事项。"""

import re
from dataclasses import dataclass, field

NUMERALS = "一二三四五六七八九十百零〇两"
TOP_HEADING = re.compile(rf"^([{NUMERALS}]+)、")
SUB_HEADING = re.compile(rf"^（([{NUMERALS}]+)）")
CHAPTER = re.compile(rf"^第([{NUMERALS}]+)章")
ARTICLE = re.compile(rf"^(第[{NUMERALS}]+条)")
TABLE = re.compile(r"^附表\s*([12])\s*[:：]")


@dataclass(frozen=True)
class SourceLine:
    pdf_page: int
    char_start: int
    char_end: int
    text: str

    def span(self) -> dict:
        return {"pdf_page": self.pdf_page, "char_start": self.char_start, "char_end": self.char_end}


@dataclass
class Section:
    section_id: str
    chapter: str | None = None
    section: str | None = None
    article_id: str | None = None
    kind: str = "section"
    lines: list[SourceLine] = field(default_factory=list)


def source_lines(pages: list[dict]) -> tuple[list[SourceLine], list[dict]]:
    lines, ignored = [], []
    for page in pages:
        for match in re.finditer(r"[^\n]+(?:\n|$)", page["text"]):
            text = match.group().strip()
            line = SourceLine(page["pdf_page"], match.start(), match.end(), text)
            if not text:
                continue
            if re.fullmatch(rf"第\s*{page['pdf_page']}\s*页", text):
                ignored.append({**line.span(), "reason": "保存件页码行", "text": text})
            else:
                lines.append(line)
    return lines, ignored


def finish(sections: list[Section], current: Section | None) -> None:
    if current and current.lines:
        sections.append(current)


def plan_subheading(line: SourceLine, chapter_number: str | None) -> tuple[str, str] | None:
    if chapter_number == "三" and (match := SUB_HEADING.match(line.text)):
        return f"plan:三:sub{match[1]}", line.text
    if chapter_number == "六" and (match := re.match(r"^(\d+)\.\s*", line.text)):
        return f"plan:六:item{match[1]}", line.text
    return None


def split_plan(lines: list[SourceLine]) -> list[Section]:
    sections, current, chapter_number = [], Section("plan:intro", kind="document_note"), None
    for line in lines:
        if match := TABLE.match(line.text):
            finish(sections, current)
            current = Section(f"plan:table{match[1]}", line.text, line.text, kind="table")
        elif match := TOP_HEADING.match(line.text):
            finish(sections, current)
            chapter_number = match[1]
            current = Section(f"plan:{chapter_number}", line.text, line.text)
        elif subheading := plan_subheading(line, chapter_number):
            if current.section_id == f"plan:{chapter_number}" and len(current.lines) == 1:
                current.section_id, current.section = subheading
            else:
                finish(sections, current)
                current = Section(subheading[0], current.chapter, subheading[1])
        current.lines.append(line)
    finish(sections, current)
    return sections


def split_regulations(lines: list[SourceLine]) -> list[Section]:
    sections, current, chapter, pending = [], Section("rules:intro", kind="document_note"), None, []
    for line in lines:
        if CHAPTER.match(line.text):
            finish(sections, current)
            chapter, pending, current = line.text, [line], None
            continue
        if match := ARTICLE.match(line.text):
            finish(sections, current)
            current = Section(f"rules:{match[1]}", chapter, match[1], match[1], "article", pending)
            pending = []
        elif re.match(r"^\d{4}\s*年.*印发", line.text):
            finish(sections, current)
            current = Section("rules:publication", section="印发及保存说明", kind="document_note")
        if current is None:
            raise ValueError(f"章标题后未识别到条款：PDF第{line.pdf_page}页 {line.text}")
        current.lines.append(line)
    if pending:
        raise ValueError("末尾章标题没有条款")
    finish(sections, current)
    return sections


def split_notice(lines: list[SourceLine]) -> list[Section]:
    sections, current, chapter_number = [], Section("notice:intro", kind="document_note"), None
    for line in lines:
        if match := TOP_HEADING.match(line.text):
            finish(sections, current)
            chapter_number = match[1]
            current = Section(f"notice:{chapter_number}", line.text, line.text)
        elif chapter_number == "四" and (match := re.match(r"^([123])、", line.text)):
            if current.section_id == "notice:四" and len(current.lines) == 1:
                current.section_id = f"notice:四:item{match[1]}"
                current.section = line.text.split("。")[0] + "。"
            else:
                finish(sections, current)
                current = Section(f"notice:四:item{match[1]}", current.chapter, line.text.split("。")[0] + "。")
        elif re.fullmatch(r"附件\s*[:：]", line.text):
            finish(sections, current)
            chapter_number = None
            current = Section("notice:attachments", section="附件清单（正文缺失）", kind="attachment_list")
        elif current.kind == "attachment_list" and line.text == "就业创业中心":
            finish(sections, current)
            current = Section("notice:issued", section="落款", kind="document_note")
        current.lines.append(line)
    finish(sections, current)
    return sections


def split_document(pages: list[dict], document_type: str) -> list[Section]:
    strategies = {
        "training_plan": split_plan,
        "training_regulations": split_regulations,
        "job_subsidy_notice": split_notice,
    }
    if document_type not in strategies:
        raise ValueError(f"未配置切分策略：{document_type}")
    lines, _ = source_lines(pages)
    return strategies[document_type](lines)


def table_layout(section: Section, pages: list[dict]) -> list[dict]:
    result = []
    for number in sorted({line.pdf_page for line in section.lines}):
        text = pages[number - 1]["layout_text"]
        boundary = re.search(r"(?m)^\s*附表\s*2\s*[:：]", text)
        start, end = 0, len(text)
        if boundary:
            if section.section_id == "plan:table1":
                end = boundary.start()
            else:
                start = boundary.start()
        result.append({"pdf_page": number, "char_start": start, "char_end": end, "text": text[start:end], "source_field": "layout_text"})
    return result
