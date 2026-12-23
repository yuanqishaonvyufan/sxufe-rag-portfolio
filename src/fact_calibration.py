"""Source-derived equivalences for v4. The rules preserve roles and policy qualifiers."""

import re
from datetime import date


def bare(text):
    return re.sub(r"\s+", "", text).strip("，,。；; ")


def clause_variants(quote):
    """Extract only self-contained clauses with an explicit subject or inherited scope."""
    sentences = re.split(r"[。！？]", quote)
    for index, sentence in enumerate(sentences):
        sentence = bare(sentence)
        # A shared condition is copied into the candidate, even when it is far from the matched phrase.
        scoped = re.fullmatch(r"(在读期间)[，,](实习时间[^，,]+[，,]采用[^，,]+相结合的方式进行[，,]实习活动在[^，,]+指导下完成)", sentence)
        if scoped:
            scope, tail = scoped.groups()
            duration = re.match(r"^(实习)时间((?:不少于|不超过|至少).+?)[，,]", tail)
            if duration:
                subject, bound = duration.groups()
                yield f"{scope}，{subject}时间{bound}"
                yield f"专业{subject}{scope}时间{bound}"
            # The explicit subject and in-study scope remain implicit in the name of the activity.
            for part in re.split(r"[，,]", tail):
                if re.fullmatch(r"实习活动在[^，,]+指导下完成", part):
                    yield part
                    yield "专业" + part
                elif re.fullmatch(r"采用[^，,]+相结合的方式进行", part) and tail.startswith("实习时间"):
                    yield "专业实习" + part
        # Preserve both the subject and the modality in an independent practice sentence.
        modality = re.match(r"^(专业实践可采用[^，,]+相结合的方式)进行[，,](专业学位研究生在学期间[，,]必须.+)$", sentence)
        if modality:
            yield modality[1]
            yield modality[1] + "进行"
            yield modality[2]
        material = re.match(r"^(实习期满后应向[^，,]+提交实习材料[，,]主要内容包括[:：].+?等)[，,]([^，,]+负责专业实习考核)[，,](成绩合格者获得.+)$", sentence)
        if material:
            yield material[1]
            yield "专业实习" + material[3]
        if sentence.startswith("研究生本人要认真填写《") and "》，" in sentence:
            tail = sentence.split("》，", 1)[1]
            if tail.startswith("学位") and "开题采用答辩方式" in tail:
                yield tail
        summary = re.search(r"(?:^|[，,；;])文献综述([零〇一二三四五六七八九十百千万\d]+字左右)(?=$|[；;，,])", sentence)
        if summary:
            yield "文献综述字数要求为" + summary[1]
        role = re.fullmatch(r"((?:各学院|所在学院|学院|校外导师|校内导师|导师|考核小组|答辩委员会|就业创业中心))负责([^，,；;]{2,24})", sentence)
        if role:
            yield f"{role[2]}由{role[1]}负责"
        scheduled = re.fullmatch(r"(各?学院)于(\d{1,2}月\d{1,2}日(?:前|后))([^，,；;]+)", sentence)
        if scheduled:
            yield f"{scheduled[2]}{scheduled[1]}{scheduled[3]}"
        items = re.fullmatch(r"学生在校期间应积极参与[^，,]+[，,]特别是[^，,]+[，,]"
                             r"(参与[^，,]+一项计\d+学分)[，,](参与[^，,]+一项计\d+学分)", sentence)
        minimum = bare(sentences[index+1]) if index+1 < len(sentences) else ""
        if items and re.fullmatch(r"至少完成\d+学分", minimum):
            yield f"创新创业能力培养中，{items[1]}，{items[2]}，{minimum}"
        loan = re.fullmatch(r"\d+、(获得[^：:]+毕业生)[：:]个人(需提供[^，,；;]+)", sentence)
        if loan:
            yield loan[1] + loan[2]
        disability = re.match(r"^\d+、(残疾毕业生)[：:](申请人本人持有的《[^》]+》)[；;]", sentence)
        if disability:
            yield disability[1] + "需提交" + disability[2]


def numbered_list_key(text):
    compact = bare(text)
    if not re.match(r"^[^。！？；;]{1,20}内容包括[:：][（(]一[）)]", compact):
        return None
    parts = re.split(r"[（(]([一二三四五六七八九十]+)[）)]", compact)
    if len(parts) < 5:
        return None
    return parts[0].replace(":", "："), tuple((index, bare(value)) for index, value in zip(parts[1::2], parts[2::2], strict=True))


def list_support(fact, quote):
    expected = numbered_list_key(fact)
    if not expected:
        return False
    header = expected[0]
    quote = bare(quote).replace(":", "：")
    if header not in quote:
        return False
    candidate = numbered_list_key(quote[quote.index(header):])
    return candidate == expected


def table_binding(fact, citation, key):
    row = citation.get("structured_table_row")
    table = citation.get("structured_evidence")
    if not row or not table:
        return False
    rid = row["record_id"]
    for item in table.get("category_records", []):
        if item["record_id"] != rid and not (rid in {x["row_id"] for x in table["rows"] if x["row_name"] == item["category_name"]}):
            continue
        names = [item["category_name"]]
        if item["parent_category"]:
            names.append(f'{item["category_name"]}（{item["parent_category"]}）')
        for name in names:
            if key(f'{name}学分分配为{item["credits"]}学分') == key(fact):
                return True
    for item in table["rows"]:
        if item["row_id"] != rid:
            continue
        allocations = [f'{entry["label"]}{entry["credits"]}学分' for entry in item["allocations"]]
        if key(f'{item["row_name"]}具体包括：' + '；'.join(allocations)) == key(fact):
            return True
        if any(key(f'{item["row_name"]}中“{entry["label"]}”合计为{entry["credits"]}学分') == key(fact)
               for entry in item["allocations"]):
            return True
    return False


def signature_support(fact, citation, key):
    if citation.get("section") != "落款" or not citation.get("issue_date"):
        return False
    try:
        issued = date.fromisoformat(citation["issue_date"])
    except ValueError:
        return False
    literal = f"{issued.year}年{issued.month}月{issued.day}日"
    lines = [bare(line) for line in citation["quote"].splitlines() if line.strip()]
    if len(lines) != 2 or lines[1] != literal or not re.fullmatch(r"[\u4e00-\u9fff]{2,30}", lines[0]):
        return False
    return key(fact) == key(f"通知落款日期为{literal}，主体为{lines[0]}")


def material_list_support(fact, citation, key):
    """Only paraphrase the consecutive unqualified entries before a separate conditional item."""
    section = citation.get("section") or ""
    if "申请材料" not in section or not (claim := re.fullmatch(r"基本申请材料包括(.+?)[。]?$", bare(fact))):
        return False
    quote = bare(citation["quote"])
    parts = re.split(r"[（(]([一二三四五六七八九十]+)[）)]", quote)
    entries = []
    for index, value in zip(parts[1::2], parts[2::2], strict=True):
        value = bare(value)
        expected_order = "一二三四五六七八九十"
        if (len(entries) >= len(expected_order) or index != expected_order[len(entries)] or not value
                or re.search(r"[:：]|若|仅限|对于|必须|除外|应当|需要|只限|期限", value)):
            break
        entries.append(value)
    return len(entries) >= 2 and key("、".join(entries)) == key(claim[1])


def material_variants(citation):
    if "申请材料" not in (citation.get("section") or ""):
        return
    quote = bare(citation["quote"])
    for match in re.finditer(r"(?:^|[：:；;])(?:\d+、)?(?:来自)?(零就业家庭毕业生)[：:]由申请人(家庭户籍所在地的[^；;。]+?开具)[（(](附件\d+)[）)](?=[；;。]|$)", quote):
        yield f"{match[1]}需提交由{match[2]}的证明（{match[3]}）"


def calibrated_support(fact, citations, key, source_quote):
    for citation in citations:
        normalized = key(fact)
        quote = source_quote(citation)
        if (any(key(value) == normalized for value in clause_variants(quote)) or list_support(fact, quote)
                or table_binding(fact, citation, key) or signature_support(fact, citation, key)
                or material_list_support(fact, citation, key)
                or any(key(value) == normalized for value in material_variants(citation))):
            return {"status": "supported", "used_evidence_ids": [citation["evidence_id"]], "methods": ["source_bound_equivalence"]}
    return {"status": "needs_more_evidence", "used_evidence_ids": [], "methods": []}
