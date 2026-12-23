"""Validate generated claims and resolve all displayed source data locally."""

import re
from itertools import combinations

from .citation_generator import citation_matches_source, generate_citation, normalize_with_offsets, source_metadata
from .qa_schema_v2 import OUTPUT_SCHEMA
from .qa_display import build_display_response
from .question_coverage import normalize_aspects
from .fact_support import automatic_support, source_quote, source_units, strip_attribution
from .fact_calibration import clause_variants
from .scoped_fact_support import plan_clause_variants, scoped_support

STATUSES = {"answered", "partial", "insufficient", "conflict"}
CITATION_KEYS = ("evidence_id", "chunk_id", "quote")
CLAIM_REFERENCE = re.compile(r"\bE\d{2,}\b|第\s*[0-9０-９一二三四五六七八九十百零〇两]+\s*页")
ARTICLE = re.compile(r"第\s*[0-9０-９一二三四五六七八九十百零〇两]+\s*条")


class AnswerFormatError(ValueError):
    pass


class CitationError(ValueError):
    pass


def string_list(values):
    if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
        raise AnswerFormatError("Expected an array of nonempty strings")
    return [value.strip() for value in values]


def resolve_citation(item, context):
    if not isinstance(item, dict) or set(item) != set(CITATION_KEYS) or any(
        not isinstance(item[key], str) or not item[key].strip() for key in CITATION_KEYS
    ):
        raise CitationError("Invalid citation format")
    source = context.get(item["evidence_id"])
    if source is None or source["chunk_id"] != item["chunk_id"]:
        raise CitationError("Citation identity does not match the context")
    quote = item["quote"]
    texts = [("text", None, source["text"])] + [
        ("table_layout", page["pdf_page"], page["text"]) for page in source.get("table_layout", [])]
    location = next(((field, page, text.find(quote)) for field, page, text in texts if quote in text), None)
    if location is None:
        raise CitationError("Citation quote is absent from the original chunk")
    field, page, start = location
    resolved = source_metadata(source)
    return {**item, **resolved, "quote_start": start, "quote_end": start + len(quote),
            "quote_source": field, "quote_pdf_page": page}


def resolve_claim(claim, context):
    if not isinstance(claim, dict) or set(claim) != {"text", "citations"} or not isinstance(claim["text"], str) or not claim["text"].strip():
        raise AnswerFormatError("Invalid claim format")
    text = claim["text"].strip()
    if not isinstance(claim["citations"], list) or not claim["citations"] or CLAIM_REFERENCE.search(text):
        raise CitationError("A claim needs valid structured citations without handwritten references")
    citations = [resolve_citation(item, context) for item in claim["citations"]]
    legal_articles = {item["article_id"] for item in citations if item["article_id"]}
    if any(re.sub(r"\s+", "", article) not in legal_articles for article in ARTICLE.findall(text)):
        raise CitationError("A named article has no matching citation")
    return {"text": text, "citations": citations}


def source_warnings(citations, context):
    warnings = []
    for eid in dict.fromkeys(item["evidence_id"] for item in citations):
        source = context[eid]
        if not source["applicable_cohort"]:
            warnings.append(f'{source["source_file"]}的适用年级尚未确认。')
        if not source["effective_status"] or source["effective_status"] == "unknown":
            warnings.append(f'{source["source_file"]}的当前有效性尚未确认。')
        if source["version_status"] == "identified_historical_batch":
            warnings.append(f'引用来自{source["applicable_cohort"]}批次，落款{source["issue_date"]}，当前能否办理尚未确认。')
        if (note := source.get("effective_status_note") or "").startswith("历史批次，"):
            warnings.append(note)
    return list(dict.fromkeys(warnings))


def validate_answer(payload, context):
    if not isinstance(payload, dict) or set(payload) != {"status", "claims", "missing_information", "warnings"}:
        raise AnswerFormatError("Invalid answer fields")
    status, claims = payload["status"], payload["claims"]
    if not isinstance(status, str) or status not in STATUSES or not isinstance(claims, list):
        raise AnswerFormatError("Invalid answer status or claims")
    missing, warnings = string_list(payload["missing_information"]), string_list(payload["warnings"])
    if (status == "insufficient") != (not claims):
        raise AnswerFormatError("Claims do not match the answer status")
    if (status in {"partial", "insufficient"} and not missing) or (status == "answered" and missing):
        raise AnswerFormatError("Missing information does not match the answer status")
    claims = [resolve_claim(claim, context) for claim in claims]
    citations = [item for claim in claims for item in claim["citations"]]
    legal_articles = {item["article_id"] for item in citations if item["article_id"]}
    for note in (*missing, *warnings):
        if CLAIM_REFERENCE.search(note) or any(
            re.sub(r"\s+", "", article) not in legal_articles for article in ARTICLE.findall(note)
        ):
            raise CitationError("A note contains a handwritten page or unverified article reference")
    sources = {(item["source_file"], item["policy_version"]) for item in citations}
    if status == "conflict" and (len(claims) < 2 or len(sources) < 2):
        raise CitationError("Conflicts require separate claims and distinct sources or versions")
    lines = [claim["text"] + " " + " ".join(f"[{eid}]" for eid in dict.fromkeys(
        item["evidence_id"] for item in claim["citations"])) for claim in claims]
    if status == "conflict":
        lines.insert(0, "资料对同一事项存在冲突，适用版本或优先级待核实。")
    if status == "insufficient":
        lines.append("现有资料不足，无法确认。")
    return {"answer": "\n".join(lines), "status": status, "claims": claims, "citations": citations,
            "missing_information": missing, "warnings": list(dict.fromkeys(warnings + source_warnings(citations, context)))}


def validate_shape(value, schema):
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict) or set(value) != set(schema["required"]):
            raise AnswerFormatError("Missing or unexpected object fields")
        for key, child in schema["properties"].items():
            validate_shape(value[key], child)
    elif kind == "array":
        if not isinstance(value, list):
            raise AnswerFormatError("Expected an array")
        for item in value:
            validate_shape(item, schema["items"])
    elif kind == "integer":
        if type(value) is not int:
            raise AnswerFormatError("Expected an integer")
    elif kind == "boolean":
        if type(value) is not bool:
            raise AnswerFormatError("Expected a boolean")
    elif not isinstance(value, str) or (not value.strip() and schema.get("minLength", 1) > 0) or ("enum" in schema and value not in schema["enum"]):
        raise AnswerFormatError("Invalid string or enum value")


def aspect_key(text):
    return normalize_with_offsets(text)[0].casefold()


def index_aspects(payload, context):
    aspects = {}
    for item in payload["coverage_items"]:
        aid, ids = item["aspect_id"], item["evidence_ids"]
        if aid in aspects or not re.fullmatch(r"A[0-9]{2,}|Q[0-9a-f]{16}", aid):
            raise AnswerFormatError("Duplicate or invalid aspect ID")
        if aid.startswith("Q") and normalize_aspects([item["aspect"]])[0]["aspect_id"] != aid:
            raise AnswerFormatError("Aspect ID and label disagree")
        if len(ids) != len(set(ids)):
            raise AnswerFormatError("Invalid coverage evidence IDs")
        aspects[aid] = item
    labels = [aspect_key(item["aspect"]) for item in aspects.values()]
    if not labels or len(labels) != len(set(labels)):
        raise AnswerFormatError("Empty or duplicate coverage dimensions")
    return aspects


def group_facts(payload, aspects):
    grouped = {aid: [] for aid in aspects}
    for fact in payload["facts"]:
        if fact["aspect_id"] not in grouped:
            raise AnswerFormatError("Each fact requires a known aspect and evidence")
        grouped[fact["aspect_id"]].append(fact)
    declared_missing = {aspect_key(text) for text in payload["missing_information"]}
    for aid, item in aspects.items():
        facts = grouped[aid]
        ids = {cite["evidence_id"] for fact in facts for cite in fact["evidence"]}
        missing = item["status"] == "missing"
        if missing != (not facts) or ids != set(item["evidence_ids"]):
            raise AnswerFormatError("Coverage and fact evidence do not agree")
        if missing != (aspect_key(item["aspect"]) in declared_missing):
            raise AnswerFormatError("Missing information and coverage do not agree")
    if declared_missing != {aspect_key(item["aspect"]) for item in aspects.values() if item["status"] == "missing"}:
        raise AnswerFormatError("Untracked missing information")
    return grouped


NUMBER = r"(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|[零〇一二两三四五六七八九十百千万]+)"
UNIT = r"学分|个月|万元|元|年|月|日|分钟|篇|万汉字|万字|汉字|字|%"
NUMERIC_FACT = re.compile(rf"(?<![0-9.,])(?:(?P<low>{NUMBER})[-–—~～至到])?(?P<high>{NUMBER})(?:个)?(?P<unit>{UNIT})")
CHINESE_DIGITS = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9), strict=True))
CHINESE_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10_000}


def numeric_value(number):
    if number[0].isascii():
        number = number.replace(",", "")
        return float(number) if "." in number else int(number)
    if not any(char in CHINESE_UNITS for char in number):
        return int("".join(str(CHINESE_DIGITS[char]) for char in number))
    total, section, digit = 0, 0, 0
    for char in number:
        if char == "万":
            total, section, digit = (section + digit or 1) * 10_000, 0, 0
        elif char in CHINESE_UNITS:
            section, digit = section + (digit or 1) * CHINESE_UNITS[char], 0
        else:
            digit = CHINESE_DIGITS[char]
    return total + section + digit


def numeric_facts(text):
    amounts = set()
    for match in NUMERIC_FACT.finditer(normalize_with_offsets(text)[0]):
        low, high, unit = match.group("low", "high", "unit")
        scale = 10_000 if unit.startswith("万") else 1
        unit = unit.removeprefix("万").removeprefix("汉")
        values = (low, high) if low else (high,)
        amounts.add((tuple(numeric_value(value) * scale for value in values), unit))
    return amounts


GENERAL_POLICY_TONE = re.compile(r"原则上|通常|一般(?:情况下)?")
POLICY_BOUND = re.compile(
    r"(?:(?P<upper>不超过|不高于|最多|至多|最高|上限(?:为)?)|"
    r"(?P<lower>不少于|不低于|至少|最少|下限(?:为)?))" + NUMERIC_FACT.pattern
)


def policy_bounds(text):
    normalized = normalize_with_offsets(text)[0]
    normalized = re.sub(r"(原则上|通常|一般(?:情况下)?)[，,：:]", r"\1", normalized)
    for clause in re.split(r"[。；，,！？;!?]", normalized):
        for match in POLICY_BOUND.finditer(clause):
            key = ("upper" if match.group("upper") else "lower", next(iter(numeric_facts(match[0]))))
            qualified = bool(GENERAL_POLICY_TONE.search(clause[:match.start()]))
            yield key, qualified


def drops_policy_bound_qualifier(text, facts):
    """Keep a source's generality on the matching numeric bound within each clause."""
    strict = {key for key, qualified in policy_bounds(text) if not qualified}
    if not strict:
        return False
    for fact in facts:
        selected = numeric_facts(fact["text"])
        for cite in fact["citations"]:
            if any(qualified and key in strict and key[1] in selected for key, qualified in policy_bounds(cite["quote"])):
                return True
    return False


def reversed_qualifier(text, citations):
    return qualifier_diagnosis(text, citations) == "conflict"


def proposition_key(text):
    normalized = re.sub(r"第[一二三四五六七八九十百0-9]+条|[。；！？，,.!?]|为", "", aspect_key(text))
    return re.sub(r"(?<!不)(?:应当|应该|应(?!届))", "", normalized)


def qualifier_diagnosis(text, citations):
    """Hard conflicts require the same literal proposition, including subject and scope."""
    normalized = proposition_key(text)
    uncertain = False
    bounds = (("不少于", "不超过"), ("不低于", "不高于"), ("至少", "至多"))
    negation = re.compile(r"(?:不得|不能|不应|不可|不允许|禁止)")
    for citation in citations:
        for clause in re.split(r"[。；！？，,.!?]", citation["quote"]):
            excerpt = proposition_key(clause)
            for lower, upper in bounds:
                for claimed, actual in ((lower, upper), (upper, lower)):
                    if claimed in normalized and actual in excerpt:
                        if normalized.replace(claimed, "BOUND") == excerpt.replace(actual, "BOUND"):
                            return "conflict"
                        uncertain = True
            if bool(negation.search(normalized)) != bool(negation.search(excerpt)):
                if negation.sub("", normalized) == negation.sub("", excerpt) and normalized and excerpt:
                    return "conflict"
                uncertain = True
    return "needs_review" if uncertain else "no_conflict"


def body_numeric_facts(text, citations):
    # A named policy year is checked against source metadata; it is not a date claim.
    for citation in citations:
        for year in re.findall(r"20\d{2}", str(citation.get("policy_version") or "")):
            text = re.sub(rf"{year}年(?=[^。；，,]{{0,30}}(?:管理办法|办法|规定))", "", text)
    return numeric_facts(text)


def semantic_key(text):
    text = aspect_key(text)
    def quantity(match):
        values, unit = next(iter(numeric_facts(match.group())))
        return "#" + "-".join(map(str, values)) + ":" + unit + "#"
    text = NUMERIC_FACT.sub(quantity, text)
    text = text.replace("论文的字数", "论文字数").replace("一般安排在", "一般在")
    text = re.sub(r"(?:为|是)(?=#)|(?<![合总共设统])计(?=#)", "", text)
    text = re.sub(r"总学分|总分|总计|共计", "合计", text)
    return re.sub(r"[。；！？，、,.!?“”‘’\"'（）()]", "", text)


def has_unverified_reference(text, articles):
    return CLAIM_REFERENCE.search(text) or any(re.sub(r"\s+", "", ref) not in articles for ref in ARTICLE.findall(text))


def validate_fact(fact, context):
    if not fact["evidence"]:
        return None, ["no_evidence"]
    selectors = "anchor_text" in fact["evidence"][0]
    if selectors and any(item["fact_id"] != fact["fact_id"] for item in fact["evidence"]):
        return None, ["wrong_fact_id"]
    citations = [generate_citation(context, item["evidence_id"], item["anchor_text"], occurrence=item["anchor_occurrence"],
                                   evidence_kind=item["evidence_kind"]) if selectors else
                 generate_citation(context, item["evidence_id"], item["anchor"], fact_text=fact["text"]) for item in fact["evidence"]]
    errors = [item["validation_status"] for item in citations if item["validation_status"] != "valid"]
    if errors:
        return None, errors
    if any(not citation_matches_source(item, context[item["evidence_id"]]) for item in citations):
        return None, ["source_mismatch"]
    articles = {item["article_id"] for item in citations}
    text = fact["text"].strip()
    if has_unverified_reference(text, articles):
        return None, ["unverified_reference"]
    if any(item["table_context_complete"] is False for item in citations):
        return None, ["table_context_incomplete"]
    amounts = set().union(*(numeric_facts(item["quote"]) for item in citations))
    if body_numeric_facts(text, citations) - amounts:
        return None, ["numeric_support_mismatch"]
    if reversed_qualifier(text, citations):
        return None, ["qualifier_support_mismatch"]
    for citation in citations:
        citation["qualifier_status"] = qualifier_diagnosis(text, [citation])
    support = automatic_support(text, citations, semantic_key, calibrated=selectors)
    methods = support["methods"]
    if support["status"] == "supported":
        citations = [item for item in citations if item["evidence_id"] in support["used_evidence_ids"]]
    else:
        indexes, method = scoped_support(text, citations, context, semantic_key, source_quote) if selectors else ([], None)
        if not indexes:
            return None, ["semantic_support_unproven"]
        citations = [citations[index] for index in indexes]
        methods = [method]
    for citation in citations:
        citation["semantic_status"] = "supported"
    return {"aspect_id": fact["aspect_id"], "text": text, "citations": citations,
            "semantic_status": "supported", "validation_status": "supported", "support_methods": methods}, []


def validate_coverage_item(item, valid, rejected):
    ids = list(dict.fromkeys(cite["evidence_id"] for fact in valid for cite in fact["citations"]))
    status = "missing"
    if valid:
        status = "partial" if rejected else item["status"]
    if item["status"] == "conflict" and valid:
        positions = [(aspect_key(fact["text"]), {(cite["source_file"], cite["policy_version"])
                      for cite in fact["citations"]}) for fact in valid]
        # The program verifies distinct positions, while reviewers determine whether they contradict.
        if not any(left != right and a.isdisjoint(b) for (left, a), (right, b) in combinations(positions, 2)):
            status = "partial"
    return {**item, "status": status, "evidence_ids": ids}


UNSUPPORTED_ERRORS = {"not_found", "unknown_evidence", "source_mismatch", "numeric_support_mismatch", "qualifier_support_mismatch", "unverified_reference"}
UNSUPPORTED_ERRORS.update({"unmatched", "invalid_occurrence", "non_contiguous_anchor", "wrong_fact_id", "wrong_evidence_kind"})


def error_status(errors):
    return "unsupported" if set(errors) & UNSUPPORTED_ERRORS else "needs_more_evidence"


def numeric_skeleton(text):
    return re.sub(r"#[0-9.\-]+:([^#]+)#", r"#VALUE:\1#", text)


def conflicting_sources(fact, context):
    calibrated = any("selector_kind" in cite for cite in fact["citations"])
    key = semantic_key(strip_attribution(fact["text"], fact["citations"], calibrated=calibrated))
    if "#" not in key:
        return []
    cited = {item["evidence_id"] for item in fact["citations"]}
    cohorts = {context[eid].get("applicable_cohort") for eid in cited} - {None, "unknown"}
    conflicts = []
    for eid, source in context.items():
        if eid in cited or (cohorts and source.get("applicable_cohort") and source["applicable_cohort"] not in cohorts):
            continue
        document = {**source, "quote": source["text"]}
        units = source_units(document, semantic_key)
        if calibrated:
            units.update(semantic_key(value) for value in clause_variants(source["text"]))
            quote = source_quote(document)
            for sentence in re.split(r"[。！？]", quote):
                units.update(semantic_key(value) for value in plan_clause_variants(source, sentence, context))
        for unit in units:
            if unit != key and numeric_skeleton(unit) == numeric_skeleton(key):
                conflicts.append(eid)
    return list(dict.fromkeys(conflicts))


def resolve_aspect(item, facts, context):
    valid, decisions, errors = [], [], []
    for index, fact in enumerate(facts, 1):
        resolved, reasons = validate_fact(fact, context)
        status = error_status(reasons) if reasons else "supported"
        decisions.append({"aspect_id": item["aspect_id"], "fact_number": index, **({"fact_id": fact["fact_id"]} if "fact_id" in fact else {}), "text": fact["text"],
                          "validation_status": status, "displayable": not reasons, "reasons": reasons})
        if resolved is not None:
            if "fact_id" in fact:
                resolved["fact_id"] = fact["fact_id"]
            valid.append(resolved)
        errors.extend(reasons)
    conflict_ids = list(dict.fromkeys(eid for fact in valid for eid in conflicting_sources(fact, context)))
    declared_conflict = item["status"] == "conflict" and len({semantic_key(fact["text"]) for fact in valid}) >= 2
    if conflict_ids or declared_conflict:
        for decision in decisions:
            if decision["validation_status"] == "supported":
                decision.update(validation_status="conflict", displayable=False, reasons=["unresolved_evidence_conflict"])
        ids = list(dict.fromkeys([*conflict_ids, *(cite["evidence_id"] for fact in valid for cite in fact["citations"])]))
        return [], {**item, "status": "conflict", "evidence_ids": ids}, decisions, errors
    if item["status"] == "conflict":
        for decision in decisions:
            if decision["validation_status"] == "supported":
                decision.update(validation_status="needs_more_evidence", displayable=False, reasons=["conflict_scope_unconfirmed"])
        return [], {**item, "status": "missing", "evidence_ids": []}, decisions, errors
    return valid, validate_coverage_item(item, valid, errors), decisions, errors


def reconcile_requirements(coverage, claims, decisions, required_aspects):
    declared = {aspect_key(item["aspect"]): item for item in coverage}
    for requirement in normalize_aspects(required_aspects):
        matched = declared.get(aspect_key(requirement["aspect"]))
        if matched is None:
            coverage.append({**requirement, "status": "missing", "evidence_ids": []})
            continue
        old_id = matched["aspect_id"]
        matched["aspect_id"] = requirement["aspect_id"]
        for fact in (*claims, *decisions):
            if fact["aspect_id"] == old_id:
                fact["aspect_id"] = requirement["aspect_id"]


def render_decision(context, coverage, claims, decisions, failures, required_aspects, *, source_limits=()):
    citations = [cite for fact in claims for cite in fact["citations"]]
    return build_display_response(claims=claims, coverage=coverage, decisions=decisions, failures=failures,
                                  requirements=normalize_aspects(required_aspects),
                                  warnings=source_warnings(citations, context), source_limits=source_limits)


def validate_anchor_answer(payload, context, *, required_aspects=()):
    validate_shape(payload, OUTPUT_SCHEMA)
    aspects = index_aspects(payload, context)
    grouped = group_facts(payload, aspects)
    claims, coverage, decisions, failures = [], [], [], []
    for aid, item in aspects.items():
        valid, aspect, fact_decisions, errors = resolve_aspect(item, grouped[aid], context)
        claims.extend(valid)
        coverage.append(aspect)
        decisions.extend(fact_decisions)
        if errors:
            failures.append({"aspect_id": aid, "reasons": list(dict.fromkeys(errors)), "semantic_status": error_status(errors)})
    reconcile_requirements(coverage, claims, decisions, required_aspects)
    return render_decision(context, coverage, claims, decisions, failures, required_aspects)


def validate_legacy_automatic(payload, context):
    """Keep the v1 wire protocol while applying the same runtime fact decisions."""
    legacy = validate_answer(payload, context)
    coverage, facts = [], []
    for index, claim in enumerate(legacy["claims"], 1):
        aid = "A01" if legacy["status"] == "conflict" else f"A{index:02}"
        evidence = [{"evidence_id": item["evidence_id"], "anchor": item["quote"]} for item in claim["citations"]]
        facts.append({"aspect_id": aid, "text": claim["text"], "evidence": evidence})
        item = next((item for item in coverage if item["aspect_id"] == aid), None)
        if item is None:
            item = {"aspect_id": aid, "aspect": "来源冲突" if legacy["status"] == "conflict" else f"事实{index}",
                    "status": "conflict" if legacy["status"] == "conflict" else "supported", "evidence_ids": []}
            coverage.append(item)
        item["evidence_ids"] = list(dict.fromkeys([*item["evidence_ids"], *(ref["evidence_id"] for ref in evidence)]))
    for name in legacy["missing_information"]:
        coverage.append({"aspect_id": f"A{len(coverage) + len(facts) + 1:02}", "aspect": name, "status": "missing", "evidence_ids": []})
    return validate_anchor_answer({"coverage_items": coverage, "facts": facts,
                                   "missing_information": legacy["missing_information"], "warnings": payload["warnings"]}, context)
