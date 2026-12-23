"""检查来源、覆盖率、重复与元数据，并生成可逐条查看的审计表。"""

import re
from collections import Counter

from .chunking import source_lines

REQUIRED_FIELDS = "chunk_id document_id source_file source_sha256 document_type document_title policy_version version_status applicable_cohort issue_date effective_status chapter section article_id pdf_pages page_start page_end text attachment_status".split()


def span_key(span: dict) -> tuple:
    return span["pdf_page"], span["char_start"], span["char_end"]


def check_provenance(chunk: dict, pages: list[dict], document: dict) -> list[str]:
    errors, excerpts = [], []
    for span in chunk.get("source_spans", []):
        number, start, end = span_key(span)
        if not (1 <= number <= len(pages) and 0 <= start < end <= len(pages[number - 1]["text"])):
            errors.append(f"{chunk['chunk_id']}: 原文位置越界")
            continue
        excerpts.append(pages[number - 1]["text"][start:end].strip())
    if "\n".join(excerpts) != chunk["text"]:
        errors.append(f"{chunk['chunk_id']}: 正文与原文位置不一致")
    if any(chunk.get(field) != document["doc_id"] for field in ("document_id", "source_sha256")):
        errors.append(f"{chunk['chunk_id']}: 文件指纹不一致")
    if chunk.get("source_file") != document["source"]:
        errors.append(f"{chunk['chunk_id']}: 来源文件不一致")
    actual_pages = sorted({span["pdf_page"] for span in chunk.get("source_spans", [])})
    if not actual_pages or actual_pages != chunk["pdf_pages"] or [chunk["page_start"], chunk["page_end"]] != [min(actual_pages), max(actual_pages)]:
        errors.append(f"{chunk['chunk_id']}: 页码元数据不一致")
    return errors


def duplicate_groups(chunks: list[dict], field: str) -> list[list[str]]:
    groups = {}
    for chunk in chunks:
        value = chunk[field]
        if field == "text":
            value = re.sub(r"\s+", "", value)
        groups.setdefault(value, []).append(chunk["chunk_id"])
    return [group for group in groups.values() if len(group) > 1]


def check_structure(document: dict, chunks: list[dict]) -> list[str]:
    if document.get("document_type") != "training_regulations":
        return []
    digits = list("一二三四五六七八九")
    numerals = digits + ["十"] + ["十" + digit for digit in digits] + ["二十"] + ["二十" + digit for digit in digits]
    articles = [chunk for chunk in chunks if chunk["article_id"]]
    if [chunk["article_id"] for chunk in articles] != [f"第{number}条" for number in numerals]:
        return ["管理办法第一至第二十九条的识别或顺序不完整"]
    if len({chunk["chapter"] for chunk in articles}) != 6 or any(not chunk["chapter"] for chunk in articles):
        return ["管理办法六章归属不完整"]
    return []


def document_checks(document: dict, pages: list[dict], chunks: list[dict]) -> dict:
    missing = Counter(field for chunk in chunks for field in REQUIRED_FIELDS if field not in chunk)
    nulls = {field: sum(chunk.get(field) is None for chunk in chunks) for field in REQUIRED_FIELDS}
    lines, ignored = source_lines(pages)
    covered = {span_key(span) for chunk in chunks for span in chunk["source_spans"]}
    uncovered = [line.span() for line in lines if span_key(line.span()) not in covered]
    errors = [error for chunk in chunks for error in check_provenance(chunk, pages, document)]
    errors.extend(check_structure(document, chunks))
    empty = [chunk["chunk_id"] for chunk in chunks if not chunk["text"].strip()]
    duplicates = duplicate_groups(chunks, "text")
    if missing or uncovered or empty or duplicates:
        errors.append(f"{document['source']}: 缺字段/未覆盖原文/空片段/重复正文检查失败")
    return {
        "source_file": document["source"], "source_sha256": document["doc_id"],
        "page_count": len(pages), "chunk_count": len(chunks),
        "processed_pdf_pages": [page["pdf_page"] for page in pages],
        "blank_pdf_pages": [page["pdf_page"] for page in pages if page["stats"]["is_blank"]],
        "anomalous_pdf_pages": [page["pdf_page"] for page in pages if page["stats"]["replacement_characters"] or page["stats"]["control_characters"]],
        "anomalous_chunk_ids": [chunk["chunk_id"] for chunk in chunks if "\ufffd" in chunk["text"] or any(ord(char) < 32 and char not in "\r\n\t" for char in chunk["text"])],
        "missing_metadata_keys": dict(missing), "null_metadata_counts": nulls,
        "empty_chunk_ids": empty, "duplicate_text_groups": duplicates,
        "uncovered_source_lines": uncovered, "ignored_page_number_lines": ignored,
        "article_ids": [chunk["article_id"] for chunk in chunks if chunk["article_id"]],
        "chapters": list(dict.fromkeys(chunk["chapter"] for chunk in chunks if chunk["chapter"])),
        "cross_page_chunks": [{"chunk_id": chunk["chunk_id"], "section_id": chunk["section_id"], "pdf_pages": chunk["pdf_pages"]} for chunk in chunks if len(chunk["pdf_pages"]) > 1],
        "errors": errors,
    }


def audit_table(chunks: list[dict]) -> list[str]:
    rows = ["| Chunk ID（前12位） | 章 | 节/条款ID | PDF物理页数组 | 字符数 |", "| --- | --- | --- | --- | ---: |"]
    for chunk in chunks:
        chapter = chunk["chapter"] or "null"
        rows.append(f"| `{chunk['chunk_id'][:12]}` | {chapter} | {chunk['section_id']} | {chunk['pdf_pages']} | {len(chunk['text'])} |")
    return rows


def document_report(document: dict, chunks: list[dict], check: dict) -> list[str]:
    rows = [f"## {document['source']}", "", f"物理页 {check['processed_pdf_pages']}；Chunk {len(chunks)} 个；正文SHA-256：`{document['doc_id']}`。", ""]
    rows.extend(audit_table(chunks))
    rows += ["", f"章/一级标题：{check['chapters']}。", f"识别条款：{check['article_ids'] or '不适用'}。", "", "跨页片段："]
    for chunk in check["cross_page_chunks"]:
        rows.append(f"- `{chunk['section_id']}` → PDF物理页 {chunk['pdf_pages']}。")
    rows += ["", f"空文本页：{check['blank_pdf_pages']}；异常字符页：{check['anomalous_pdf_pages']}；异常字符Chunk：{len(check['anomalous_chunk_ids'])}；空Chunk：{len(check['empty_chunk_ids'])}；重复正文组：{len(check['duplicate_text_groups'])}。",
             f"缺少必填元数据键：{check['missing_metadata_keys'] or '0'}；未覆盖的非空原文行：{len(check['uncovered_source_lines'])}；剔除页码行：{len(check['ignored_page_number_lines'])}。", "",
             "合法null字段计数（未知或结构上不适用，不等于缺键）：", ""]
    rows += [f"- `{key}`：{value}。" for key, value in check["null_metadata_counts"].items() if value]
    rows += ["", "资料问题（继承已审阅目录，未自行补齐）：", ""]
    rows += [f"- {issue}。" for issue in document.get("issues", [])]
    return rows + [""]


def audit_documents(results: list[tuple]) -> tuple[str, dict]:
    checks = [document_checks(*result) for result in results]
    chunks = [chunk for _, _, group in results for chunk in group]
    duplicates = duplicate_groups(chunks, "chunk_id")
    errors = [error for check in checks for error in check["errors"]]
    if duplicates:
        errors.append("存在重复Chunk ID")
    summary = {"documents": len(results), "physical_pages": sum(len(pages) for _, pages, _ in results), "chunks": len(chunks), "chunks_per_document": {check["source_file"]: check["chunk_count"] for check in checks}, "errors": len(errors)}
    audit = {"summary": summary, "documents": checks, "duplicate_chunk_ids": duplicates, "errors": errors}
    report = ["# Task 01：解析与切分审计", "", "所有页码均为1起始PDF物理页，和印刷页码分开；目录中的政策日期及未知状态原样保留。", "",
              f"共{len(results)}份PDF、{summary['physical_pages']}个物理页、{len(chunks)}个Chunk；审计错误{len(errors)}，重复Chunk ID组{len(duplicates)}。", ""]
    for (document, _, group), check in zip(results, checks, strict=True):
        report.extend(document_report(document, group, check))
    report += ["## 方法与边界", "", "- 培养方案按一级、二级标题和实践小项切分。附表1课程表（含续表）整体保存；附表2文献表整体保存。表格的`table_layout`另保留原PDF版面文本及位置，不按文本行猜测合并单元格，也未声明已恢复单元格语义。",
               "- 管理办法按章、条切分，章标题并入本章第一条；跨页条款完整合并。所有条款原文保留，第一版未进行字符长度二次切分，避免拆断开题等完整要求。",
               "- 通知申报条件整体保留（含总对象、五类条件及只选一类限制）；金额与本科已领取限制同片段；材料与证明日期整体保留；工作要求按编号切分，报送事项跨页合并。附件只保留原有名称清单，不生成附件正文。",
               "- `notice_context`区分落款年份2026与毕业届别2027；`date_events`只绑定目录中已经核对且出现在本片段的原文月日/主体。`explicit_year`、`normalized_date`保持null，不生成2027年9月，也不把学院节点当作学生个人截止日。",
               "- 每页原文和统计写入`data/processed/pages/<SHA-256>.jsonl`，空白页也占原物理位置。片段逐行`source_spans`为Python字符串下标（0起始、右端不含），可从对应页原文精确重建`text`；仅剔除完整匹配物理页号的保存件页码行。",
               "- 中文换行和PDF抽取中的内部空格未改写；`text`保留原文顺序。文献表等复杂区域以`table_layout`及原PDF为核对依据，不把普通抽取顺序认定为视觉阅读顺序。",
               "- 空白页不是空Chunk；未知政策日期、适用年级、非条款文档的article_id以及前言/落款的chapter/section可以为null。`version_status`和`effective_status`使用明确状态，不把未知有效性当作现行有效。",
               "- 本模块只适配首批三类文档，不是通用PDF版面识别器；没有OCR、Embedding、数据库、LLM或HTTP服务。", "",
               "## 运行与核验", "", "```powershell", ".\\.venv\\Scripts\\python.exe -X utf8 -B -m src.build_knowledge_base", ".\\.venv\\Scripts\\python.exe -X utf8 -B -m unittest discover -s tests -v", "```", "",
               "机器审计见`outputs/audit/task01/chunk_audit.json`。必填键、非空原文覆盖和逐字符来源在写出前核验；失败时停止生成。测试与原件保全验收记录另见`outputs/task01_acceptance.md`。", "",
               "实现先例：复用旧项目逐页/指纹设计，按本任务替换固定窗口边界。[pypdf 6.21.4官方文本提取文档](https://pypdf.readthedocs.io/en/6.21.4/user/extract-text.html)说明layout文本和PDF表格语义的限制；本轮未复制外部仓库实现。", ""]
    return "\n".join(report), audit
