"""逐页解析；保留原文、版面文本和空白页的位置。"""

from hashlib import sha256
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader


def text_statistics(text: str) -> dict:
    return {
        "characters": len(text),
        "non_whitespace_characters": sum(not char.isspace() for char in text),
        "line_count": len(text.splitlines()),
        "is_blank": not text.strip(),
        "replacement_characters": text.count("\ufffd"),
        "control_characters": sum(ord(char) < 32 and char not in "\n\r\t" for char in text),
    }


def parse_page(page, number: int) -> dict:
    text = page.extract_text() or ""
    return {
        "pdf_page": number,
        "text": text,
        "layout_text": page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or "",
        "stats": text_statistics(text),
        "width": float(page.mediabox.width),
        "height": float(page.mediabox.height),
        "rotation": page.rotation,
    }


def parse_pdf(path: Path) -> list[dict]:
    # 哈希与解析使用同一份字节，避免两次读取之间的文件变化。
    raw_bytes = path.read_bytes()
    digest = sha256(raw_bytes).hexdigest()
    reader = PdfReader(BytesIO(raw_bytes), strict=True)
    if reader.is_encrypted:
        raise ValueError(f"PDF已加密，不能直接解析：{path.name}")
    pages = []
    for number, page in enumerate(reader.pages, start=1):
        record = parse_page(page, number)
        record.update(document_id=digest, source_file=path.name, source_sha256=digest)
        pages.append(record)
    if not pages:
        raise ValueError(f"PDF没有页面：{path.name}")
    return pages
