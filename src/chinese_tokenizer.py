"""同一分词规则用于查询与语料；只做字面规范化，不进行语义扩展。"""

import re
import unicodedata
from pathlib import Path

import jieba

TOKENIZER_VERSION = "bm25-lexical-v1"
NUMERALS = "零〇一二两三四五六七八九十百千"
PROTECTED = re.compile(
    rf"(?P<article>第\s*[{NUMERALS}\d\s]+[条章])"
    r"|(?P<document>\[\s*\d{4}\s*\]\s*\d+\s*号)"
    r"|(?P<date>(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*日)"
    r"|(?P<year_month>\d{4}\s*年\s*\d{1,2}\s*月)"
    r"|(?P<cohort>\d{4}\s*届)"
    r"|(?P<quantity>\d+(?:\.\d+)?(?:\s*[-—~至]\s*\d+(?:\.\d+)?)?\s*(?:万汉字|万字|学分|个?月|分钟|小时|年|元|篇|字|天|周))"
)
STOP_WORDS = frozenset("的 了 和 与 及 或 是 按 所附 什么 哪些 如何 是否".split())


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().replace("〔", "[").replace("〕", "]")
    text = re.sub(r"\d{1,3}(?:,\d{3})+", lambda match: match[0].replace(",", ""), text)
    return re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)


def chinese_number(text: str) -> int:
    if text.isdigit():
        return int(text)
    digits = dict(zip("零〇一二两三四五六七八九", [0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9]))
    total, number = 0, 0
    for char in text:
        if char in digits:
            number = digits[char]
        else:
            total += (number or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            number = 0
    return total + number


def protected_tokens(match: re.Match) -> list[str]:
    value = re.sub(r"\s+", "", match[0])
    numbers = re.findall(r"\d+", value)
    kind = match.lastgroup
    if kind == "article":
        label = "条款" if value.endswith("条") else "章节"
        return [value, f"{label}:{chinese_number(value[1:-1])}"]
    if kind == "document":
        return [f"文号:{numbers[0]}:{int(numbers[1])}", *numbers]
    if kind == "date":
        month, day = map(int, numbers[-2:])
        tokens = [f"月日:{month:02}-{day:02}"]
        if len(numbers) == 3:
            tokens += [f"日期:{numbers[0]}-{month:02}-{day:02}", f"年月:{numbers[0]}-{month:02}", numbers[0]]
        return tokens
    if kind == "year_month":
        return [f"年月:{numbers[0]}-{int(numbers[1]):02}", numbers[0]]
    if kind == "cohort":
        return [f"届别:{numbers[0]}", numbers[0]]
    value = re.sub(r"[—~至]", "-", value)
    unit = re.search(r"[^\d.\-]+$", value)[0]
    return [value, *re.findall(r"\d+(?:\.\d+)?", value), unit]


class ChineseTokenizer:
    def __init__(self, cache_dir: Path | None = None):
        self.jieba = jieba.Tokenizer()
        cache_dir = cache_dir or Path(__file__).resolve().parents[1] / "data/processed/bm25_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.jieba.tmp_dir = str(cache_dir)
        terms = Path(__file__).with_name("retrieval_terms.txt").read_text(encoding="utf-8")
        for term in terms.splitlines():
            if term and not term.startswith("#"):
                self.jieba.add_word(term.strip())

    def plain_tokens(self, text: str) -> list[str]:
        return [word for word in self.jieba.lcut_for_search(text, HMM=False) if re.search(r"\w", word) and word not in STOP_WORDS]

    def tokenize(self, text: str) -> list[str]:
        if not isinstance(text, str):
            raise TypeError("查询和语料必须是字符串")
        text = normalize_text(text)
        tokens, start = [], 0
        for match in PROTECTED.finditer(text):
            tokens.extend(self.plain_tokens(text[start:match.start()]))
            tokens.extend(protected_tokens(match))
            start = match.end()
        return tokens + self.plain_tokens(text[start:])
