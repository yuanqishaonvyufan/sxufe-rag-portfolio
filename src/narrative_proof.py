"""Exact, source-bound grammar for attribution and enumerated-list membership.

No fuzzy score, model judgment or historical labels are used as proof.
"""

import re
from pathlib import PureWindowsPath
from .fact_support import source_quote


def attributed_body(text, citations):
    for cite in citations:
        title = PureWindowsPath(cite["source_file"]).stem.split("_")[0]
        variants = {title, re.sub(r"[（(]\d{6}[）)]$", "", title)}
        for name in variants:
            for prefix in (name + "规定", "根据" + name, "根据" + name + "规定"):
                if text.startswith(prefix):
                    return text[len(prefix):].lstrip("，,：: ")
        identity = re.fullmatch(r"(.+?)(硕士|博士)研究生培养方案(?:[（(].+[）)])?", title)
        if identity:
            base = identity[1] + identity[2]
            for subject in (base + "研究生", base):
                if text.startswith(subject):
                    tail = text[len(subject):]
                    row = cite.get("structured_table_row")
                    if tail.startswith(("在读期间", "专业实习")) or (row and tail.startswith(row["row_header"])):
                        return tail
    return text


def list_member_supported(text, citations, key):
    match = re.fullmatch(r"(.{2,20}?)(?:包括|包含)[：:]?(.+?)[。]?", text)
    if not match:
        return False
    header, body = match.groups()
    for cite in citations:
        quote = re.sub(r"\s+", "", source_quote(cite))
        section = re.sub(r"^[一二三四五六七八九十]+[、.．]", "", cite.get("section") or "")
        explicit = re.search(re.escape(header) + r"(?:包括|包含)[：:]", quote)
        if not explicit and key(header) != key(section):
            continue
        listing = quote[explicit.end():] if explicit else quote
        # Every candidate is a complete original numbered entry. Conditions inside
        # the entry cannot be silently omitted or borrowed from another entry.
        entries = re.split(r"[（(][一二三四五六七八九十]+[）)]", listing)[1:]
        for entry in entries:
            first = re.split(r"[。；;]", entry, maxsplit=1)[0].strip()
            if first and key(first) == key(body):
                return True
    return False


def complete_literal_clause(text, citations):
    """Accept a complete explicit requirement occurring verbatim between source boundaries."""
    import unicodedata
    compact = lambda s: re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))
    claim = compact(text).rstrip("。；;！!？?")
    if not re.match(r"^(?:(?:要求|规定)(?:研究生|学生|申请人)|(?:研究生|学生|申请人|各学院)(?:根据|应|须|必须|不得))", claim):
        return False
    for cite in citations:
        if cite.get("structured_table_row"):
            continue
        quote = compact(source_quote(cite))
        start = quote.find(claim)
        if start < 0 or not claim:
            continue
        end = start + len(claim)
        left_ok = start == 0 or quote[start-1] in "，,；;。！？:：)）"
        right_ok = end == len(quote) or quote[end] in "；;。！？:："
        if left_ok and right_ok:
            return True
    return False
