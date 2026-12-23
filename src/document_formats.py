"""Bounded, content-aware local file inspection before choosing a parser."""
import zipfile
from pathlib import Path

MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_PACKAGE_BYTES = 96 * 1024 * 1024
TEXT_FORMATS = {'txt', 'md', 'markdown', 'csv', 'tsv', 'html', 'htm'}
IMAGE_FORMATS = {'png', 'jpg', 'jpeg', 'webp', 'bmp', 'gif', 'tif', 'tiff'}
NATIVE_FORMATS = {'docx', 'pptx', 'xlsx'}
LEGACY_FORMATS = {'doc', 'ppt', 'xls', 'rtf', 'odt', 'ods', 'odp', 'epub', 'ofd'}
SUPPORTED_FORMATS = {'pdf'} | TEXT_FORMATS | IMAGE_FORMATS | NATIVE_FORMATS | LEGACY_FORMATS
MIME_TYPES = {'pdf': 'application/pdf', 'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
    'webp': 'image/webp', 'bmp': 'image/bmp', 'gif': 'image/gif', 'tif': 'image/tiff', 'tiff': 'image/tiff',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'txt': 'text/plain', 'md': 'text/plain', 'markdown': 'text/plain', 'csv': 'text/csv',
    'tsv': 'text/tab-separated-values'}


class DocumentError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def checked_package(path, required=None):
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 4096 or sum(item.file_size for item in entries) > MAX_PACKAGE_BYTES:
                raise DocumentError('limit_exceeded', '文档解压后过大，请拆分后上传。')
            if any(item.flag_bits & 1 for item in entries):
                raise DocumentError('encrypted', '加密文档需要先在本机解密。')
            names = set(archive.namelist())
            if required and required not in names:
                raise DocumentError('format_mismatch', '文件内容与扩展名不一致。')
            if archive.testzip() is not None:
                raise DocumentError('damaged', '文档压缩包校验失败。')
    except zipfile.BadZipFile:
        raise DocumentError('damaged', '文档损坏，或文件内容与扩展名不一致。') from None


def decode_text(data):
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            value = data.decode('utf-16')
            if '\x00' not in value:
                return value
        except UnicodeError:
            pass
        raise DocumentError('encoding', 'UTF-16 文本损坏，请另存为 UTF-8 后上传。')
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            value = data.decode(encoding)
            if '\x00' not in value:
                return value
        except UnicodeError:
            pass
    raise DocumentError('encoding', '文本编码无法识别，请另存为 UTF-8 后上传。')


def inspect_file(path):
    path = Path(path)
    kind = path.suffix.lower().lstrip('.')
    if kind not in SUPPORTED_FORMATS:
        raise DocumentError('unsupported', '暂不支持此格式；请上传 PDF、Office、文本、网页或图片文件。')
    if not 0 < path.stat().st_size <= MAX_FILE_BYTES:
        raise DocumentError('limit_exceeded', '文件为空或超过 16 MiB，请拆分后上传。')
    header = path.read_bytes()[:16]
    page_count = None
    if kind == 'pdf':
        from pypdf import PdfReader
        if not header.startswith(b'%PDF-'):
            raise DocumentError('format_mismatch', '文件内容不是 PDF。')
        try:
            pdf = PdfReader(path)
            if pdf.is_encrypted:
                raise DocumentError('encrypted', 'PDF 已加密，请先在本机解密。')
            page_count = len(pdf.pages)
            if not page_count:
                raise ValueError('empty')
        except DocumentError:
            raise
        except Exception:
            raise DocumentError('damaged', 'PDF 无法打开或没有可读页面。') from None
    elif kind in NATIVE_FORMATS:
        required = {'docx': 'word/document.xml', 'pptx': 'ppt/presentation.xml', 'xlsx': 'xl/workbook.xml'}[kind]
        if header.startswith(b'\xd0\xcf\x11\xe0'):
            raise DocumentError('encrypted', 'Office 文档可能已加密，请先在本机解密。')
        checked_package(path, required)
    elif kind in IMAGE_FORMATS:
        from PIL import Image
        try:
            with Image.open(path) as image:
                actual = image.format.lower()
                expected = {'jpg': 'jpeg', 'tif': 'tiff'}.get(kind, kind)
                if actual != expected:
                    raise DocumentError('format_mismatch', '图片内容与扩展名不一致。')
                if image.width * image.height > 24_000_000 or getattr(image, 'n_frames', 1) > 32:
                    raise DocumentError('limit_exceeded', '图片尺寸或帧数过大，请拆分后上传。')
                image.verify()
        except DocumentError:
            raise
        except Exception:
            raise DocumentError('damaged', '图片无法读取。') from None
    elif kind in TEXT_FORMATS:
        decode_text(path.read_bytes())
    elif kind in {'doc', 'ppt', 'xls'}:
        if not header.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
            raise DocumentError('format_mismatch', '旧版 Office 文件内容与扩展名不一致。')
    elif kind == 'rtf':
        if not header.lstrip().startswith(b'{\\rtf'):
            raise DocumentError('format_mismatch', '文件内容不是 RTF。')
    else:
        checked_package(path)
    return {'source_format': kind, 'page_count': page_count}
