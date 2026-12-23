"""Generate bounded notice guidance from the locally verified document catalog."""

import json
import re
from pathlib import Path
from hashlib import sha256

CATALOG = Path(__file__).resolve().parents[1] / "knowledge_base/document_catalog.json"


ACADEMIC_DEGREE = re.compile(r"学术型|学术学位|学术硕士|学硕(?!士)")
PROFESSIONAL_DEGREE = re.compile(r"专业学位|专业型|专硕")
CULTIVATION_POLICY = re.compile(r"培养|实习|实践|学分|学制|开题|论文|答辩|毕业(?:条件|要求)|学位(?:要求|授予)")


def academic_policy_gap(question, resolved_question, context):
    """Do not use professional-degree rules to answer an academic-degree requirement."""
    explicit_degree = ACADEMIC_DEGREE.search(question) or PROFESSIONAL_DEGREE.search(question)
    target = question if explicit_degree else resolved_question
    if (not ACADEMIC_DEGREE.search(target) or PROFESSIONAL_DEGREE.search(target)
            or not CULTIVATION_POLICY.search(target + " " + resolved_question)):
        return None
    if any(ACADEMIC_DEGREE.search(str(source.get(field) or ""))
           for source in context.values() for field in ("source_file", "section", "applicable_cohort")):
        return None
    topic = "实习或实践学分要求" if re.search(r"实习|实践", target + " " + resolved_question) else "相关培养要求"
    return f"学术学位硕士的{topic}，请向学院核对你所在专业和年级的培养方案。"


def notice_limits(question, context):
    candidates = [item for item in context.values() if item.get("notice_context")
                  and item.get("version_status") == "identified_historical_batch"]
    if not candidates or not re.search(r"通知|补贴|报送|申请|附件|到账|延期", question):
        return []
    try:
        records = json.loads(CATALOG.read_bytes())["documents"]
    except (OSError, ValueError, KeyError):
        return []
    by_source = {item["source_file"]: item for item in records}
    verified = []
    for item in candidates:
        entry = by_source.get(item["source_file"], {})
        if (entry.get("version_status") == item["version_status"] and entry.get("issue_date") == item["issue_date"]
                and entry.get("applicable_cohort") == item["applicable_cohort"]
                and item.get("notice_context", {}).get("student_submission_deadline") == entry.get("student_submission_deadline")
                and item.get("notice_context", {}).get("payment_date") == entry.get("payment_date")
                and item.get("attachment_status", {}).get("missing") == entry.get("attachments_missing")):
            verified.append(entry)
    sources = {entry["source_file"] for entry in verified}
    if len(sources) != 1 or len(verified) != len(candidates):
        return []
    entry = verified[0]
    pdf = CATALOG.parents[1] / "data/raw" / entry["source_file"]
    try:
        if sha256(pdf.read_bytes()).hexdigest() != entry.get("source_sha256"):
            return []
    except OSError:
        return []
    limits = []
    if re.search(r"时间|期限|截止|节点|延期|补报|到账|何时", question):
        if all("student_submission_deadline" in entry and entry["student_submission_deadline"] is None for entry in verified):
            limits.append("当前已入库通知无法确认个人提交截止日期，请向学院进一步核实。")
        if all("payment_date" in entry and entry["payment_date"] is None for entry in verified):
            limits.append("当前已入库通知无法确认实际到账日期。")
        if all("不确认延期或补报" in entry.get("current_validity", "") for entry in verified):
            limits.append("现有资料无法确认是否延期或补报，请向学院进一步核实。")
    if re.search(r"附件|材料|表单", question) and all(entry.get("attachments_missing") for entry in verified):
        limits.append("当前已入库通知所列附件中有正文缺失，无法核对相应表单内容。")
    if all("历史批次" in entry.get("current_validity", "") for entry in verified):
        limits.append("现有通知适用于相应历史批次，当前能否办理尚未确认。")
    return limits
