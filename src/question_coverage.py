"""Plan question requirements independently of the generated answer and of evaluation gold."""

import hashlib
import re

from .citation_generator import normalize_with_offsets

NUMBERED = re.compile(r"(?m)^\s*(?:[0-9]+[.、)）]|[一二三四五六七八九十]+、)\s*(\S[^\r\n]*)")


def normalize_aspects(values):
    if isinstance(values, (str, dict)):
        raise ValueError("Required aspects must be a sequence")
    aspects = {}
    for value in values:
        label = value.get("aspect") if isinstance(value, dict) else value
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Each aspect needs a nonempty label")
        label = label.strip()
        key = normalize_with_offsets(label)[0].casefold()
        aid = "Q" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        if isinstance(value, dict) and value.get("aspect_id", aid) != aid:
            raise ValueError("Aspect ID does not match its label")
        aspects[aid] = {"aspect_id": aid, "aspect": label}
    return tuple(aspects.values())


def plan_question(question, required_aspects=()):
    supplied = normalize_aspects(required_aspects)
    numbered = NUMBERED.findall(question)
    if supplied:
        labels = [*supplied, *numbered]
        origin, review = "caller_analysis", False
    elif numbered:
        labels, origin, review = numbered, "explicit_numbered_question", False
    else:
        text = re.sub(r"(?:是什么|有哪些|如何安排|怎么样)$", "", question.strip().rstrip("？?。"))
        text = re.sub(r"^(?:请)?(?:分别)?(?:说明|介绍|列出)[：:]?", "", text)
        labels = [item.strip() for item in re.split(r"[、；;\n]|以及|和|及", text) if item.strip()]
        origin, review = "local_question_analysis", True
    return {"aspects": normalize_aspects(labels), "origin": origin, "needs_review": review,
            "limitation": "本地规则仅识别显式并列需求，隐含细项须由独立问题分析或调用方清单确认。" if review else None}


TOPIC_HINTS = {
    "资格与适用范围": r"申请|申报|哪些人|适用|对象|资格",
    "金额与标准": r"补贴|资助|金额|费用|多少钱",
    "时间与期限": r"时间|何时|多久|时长|截止|日期|年限|学制",
    "材料与证明": r"材料|附件|证明|表单",
    "程序与责任主体": r"流程|程序|由谁|报送|提交|办理|组织|审批|授予",
    "限制与例外": r"限制|例外|不得|仅限|条件",
    "培养与课程要求": r"培养|课程|学分|补修",
    "实践与考核": r"实习|实践|考核|计分",
    "论文与答辩要求": r"论文|开题|评审|答辩|文献|综述",
    "资料时效与完整性": r"通知|现行|有效|延期|到账|附件",
}


def topic_hints(question):
    return [label for label, pattern in TOPIC_HINTS.items() if re.search(pattern, question)]


def plan_question_topics(question, required_aspects=()):
    plan = plan_question(question, required_aspects)
    if plan["origin"] == "local_question_analysis":
        # Split explicit requests, but keep qualification/exception and time ranges attached.
        body = re.sub(r"^(?:按|依据|根据)[^，,\n]+[，,]", "", question.strip(), count=1)
        body = re.sub(r"^(?:请)?(?:分别)?(?:说明|介绍|列出)[：:]?", "", body)
        pieces = re.split(r"[、；;，,？?\n]|以及|(?:和|及)(?=适用|截止|到账|提交|附件|办理|例外|学位|答辩|学分|字数|时长|时间节点)", body)
        labels = []
        for piece in pieces:
            label = re.sub(r"(?:是什么|有哪些|是什么要求|有什么要求|如何安排)$", "", piece.strip())
            if label and not re.match(r"^(?:若|如遇|除非|除外|仅限|否则)", label):
                labels.append(label)
            elif label and labels:
                labels[-1] += "，" + label
        plan["aspects"] = normalize_aspects(labels) if labels else plan["aspects"]
    return {**plan, "topic_hints": topic_hints(question), "origin": plan["origin"] if not plan["needs_review"] else "local_rule_hints",
            "limitation": "本地规则只提供需检查的线索。独立需求由同一次模型生成分析，隐含需求仍需评测核对。"}


# These rules describe subquestions, with no answers, policy text or fixture IDs.
CREDIT_DIMENSIONS = (
    (r"总学分|学分要求|学分分配|多少学分", "总学分"),
    (r"各类|分类|学分要求|学分分配", "课程及实践类别学分分配"),
    (r"补修|学分要求", "补修课计分规则"),
)
PRACTICE_DIMENSIONS = (
    (r"多久|时长|时间", "实习时长", "实践组织方式"),
    (r"指导|导师", "校外导师指导职责"),
    (r"考核", "实习考核", "不同实践活动的考核范围"),
    (r"材料", "实习材料"),
    (r"计分|学分", "实践环节总学分", "专业实习学分", "案例教学计分", "创新创业计分"),
)
PROPOSAL_DIMENSIONS = (
    (r"内容|包含|包括", "开题报告内容"),
    (r"何时|时间|期限", "开题完成时间"),
    (r"小组|组[成员]", "考核小组人数", "校外专家比例"),
    (r"综述|文献", "参考文献数量", "文献综述篇幅"),
    (r"答辩", "答辩时长", "答辩提问", "修改意见及签署"),
)
THESIS_DIMENSIONS = (
    (r"选题", "论文选题要求"),
    (r"写作|撰写", "进入撰写阶段的条件", "论文撰写时长"),
    (r"字数|篇幅", "论文字数"),
    (r"提交", "提交时间", "提交要求"),
    (r"评审|盲审", "论文评审方式"),
    (r"答辩", "论文答辩要求"),
    (r"授予|管理要求", "学位授予程序"),
)
NOTICE_DIMENSIONS = (
    (r"哪些人|资格|对象|适用", "适用毕业批次", "申请资格"),
    (r"限制|例外|条件", "申请限制"),
    (r"补贴标准|金额|多少钱|哪些人能申请", "补贴标准"),
    (r"材料|附件", "申请材料", "附件正文是否齐备"),
    (r"时间节点|报送时间", "通知落款日期", "学院报送时间节点", "延期或补报安排", "实际到账日期"),
    (r"个人.{0,5}(?:截止|期限)", "个人提交截止日期"),
    (r"到账", "实际到账日期"),
    (r"延期|补报", "延期或补报安排"),
)


def atomic_dimensions(question, base_labels):
    """Recognize policy-intent phrases and retain explicit clauses outside those rules."""
    rules = []
    body = re.sub(r"^(?:按|依据|根据)[^，,\n]+[，,]", "", question, count=1)
    # A conditional or specified audience needs its original wording.
    checked = re.sub(r"^(?:所附)?20\d{2}届(?=一次性求职补贴)", "", body)
    if re.search(r"若|如果|除非|除外|否则|有条件|仅限|(?:20\d{2}级|20\d{2}届|在职生|留学生|非全日制)", checked):
        return base_labels
    if "学制" in body:
        rules.append((r"学制", "基本学制", "最长学习年限"))
    if re.search(r"培养目标|学制|课程学分|学分要求|学分分配|补修", body) and not re.search(r"实践[环活]|实习", body):
        rules.extend([CREDIT_DIMENSIONS[0], CREDIT_DIMENSIONS[1], CREDIT_DIMENSIONS[2],
                      (r"培养目标", "培养目标"), (r"培养目标|学制|学分要求|适用年级", "适用年级"),
                      (r"学分要求|现行|有效", "培养方案现行有效性")])
    if re.search(r"实习|实践", body):
        rules.extend(PRACTICE_DIMENSIONS)
    if "开题" in body:
        rules.extend(PROPOSAL_DIMENSIONS)
    if "论文" in body:
        rules.extend(THESIS_DIMENSIONS)
        if re.search(r"管理要求|现行|有效", body):
            rules.append((r"管理要求|现行|有效", "论文管理规定现行有效性"))
    if re.search(r"求职补贴|补贴通知|补贴申[报请]", body):
        rules.extend(NOTICE_DIMENSIONS)
    labels = [label for expression, *dimensions in rules if re.search(expression, body) for label in dimensions]
    if not labels:
        return base_labels
    labels.extend(label for label in base_labels if not any(re.search(expression, label) for expression, *_ in rules))
    return labels


def plan_atomic_question(question, required_aspects=()):
    plan = plan_question_topics(question, required_aspects)
    if plan["needs_review"]:
        labels = [item["aspect"] for item in plan["aspects"]]
        plan["aspects"] = normalize_aspects(atomic_dimensions(question, labels))
        plan["origin"] = "atomic_rule_hints"
        plan["limitation"] = "规则按措辞识别部分细项。模型仍需补充未识别的独立需求。"
    return plan


def category_total_claim(text, row):
    label = re.escape(row["row_header"])
    return bool(re.search(rf"{label}(?:的)?(?:学分分配|总学分|合计|计|共|为|[0-9一二三四五六七八九十])",
                          normalize_with_offsets(text)[0]))


def check_category_coverage(coverage, claims, context):
    """A category allocation is complete only when every verified group is supported."""
    tables = {table["record_id"]: table for item in context.values()
              if (table := item.get("structured_evidence")) and table.get("category_records")}
    if len(tables) != 1:
        return []
    table, = tables.values()
    required = {entry["category_name"] for entry in table["category_records"]}
    diagnostics = []
    for item in coverage:
        if item["aspect"] != "课程及实践类别学分分配" or item["status"] not in {"supported", "partial"}:
            continue
        found = {row["row_header"] for claim in claims if claim["fact_id"] in item["fact_ids"]
                 for cite in claim["citations"] if (row := cite.get("structured_table_row"))
                 and row["table_id"] == table["record_id"] and row["credit_cells"] and not row["total_row"]
                 and category_total_claim(claim["text"], row)}
        missing = sorted(required - found)
        if missing:
            item["status"] = "partial" if found & required else "missing"
            diagnostics.append({"aspect_id": item["aspect_id"], "reason": "verified_credit_categories_incomplete",
                                "missing_categories": missing})
    return diagnostics


def check_explicit_requirements(coverage, claims):
    """Check declared organization/form dimensions in answer text, never in quotes alone.

    This narrow check does not claim to discover all implicit requirements of an arbitrary question.
    """
    diagnostics = []
    for item in coverage:
        if item["status"] not in {"supported", "partial"} or not re.search(r"组织(?:方式|形式)", item["aspect"]):
            continue
        texts = [fact["text"] for fact in claims if fact["fact_id"] in item["fact_ids"]]
        if not any(re.search(r"(?:采用|采取|集中|分散|分段).{0,80}(?:方式|结合)", re.sub(r"\s+", "", text)) for text in texts):
            item["status"] = "partial" if texts else "missing"
            diagnostics.append({"aspect_id": item["aspect_id"], "reason": "organization_not_explicit_in_fact_text"})
    return diagnostics
