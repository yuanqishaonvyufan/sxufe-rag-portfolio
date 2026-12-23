"""Route non-PDF inputs into immutable, typed source units and bounded chunks."""
import json
import os
import subprocess
from hashlib import sha256

from .document_formats import DocumentError, IMAGE_FORMATS, LEGACY_FORMATS
from .mineru_parser import RAW_CACHE_VERSION, load_structured
from .native_documents import NATIVE_VERSION, read_native
from .source_locations import validate_locator
from .table_text import table_rows

DOCUMENT_ADAPTER_VERSION = 'document-locators-v1:' + NATIVE_VERSION
METADATA = ('document_id', 'source_file', 'source_sha256', 'document_type', 'document_title',
    'policy_version', 'version_status', 'applicable_cohort', 'issue_date', 'effective_status',
    'effective_status_note', 'attachment_status', 'version', 'notice_context', 'date_events')


def parse_other_local(path, settings, kind):
    tier = 'basic' if kind in IMAGE_FORMATS else 'flash'
    digest = sha256(path.read_bytes()).hexdigest()
    directory = settings.cache / sha256(f'{digest}:{RAW_CACHE_VERSION}:native:{tier}'.encode()).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    archive, complete = directory / 'result.zip', directory / 'manifest.json'
    if complete.exists():
        record = json.loads(complete.read_text(encoding='utf-8'))
        if record['source_sha256'] != digest or record['zip_sha256'] != sha256(archive.read_bytes()).hexdigest():
            raise DocumentError('integrity', '解析缓存校验失败。')
    else:
        with (directory / 'started.json').open('x', encoding='utf-8') as stream:
            json.dump({'source_sha256': digest, 'automatic_retry': False}, stream)
        env = dict(os.environ, MINERU_HOME=str(settings.home), MINERU_MODEL_SOURCE='local',
            MINERU_MODEL_SMALL_BACKEND='onnx', MINERU_UPDATE_CHECK_ENABLED='false', HF_HUB_OFFLINE='1', PYTHONUTF8='1')
        parse_path = path
        if kind == 'tif':
            parse_path = directory / 'source.tiff'
            if not parse_path.exists():
                parse_path.write_bytes(path.read_bytes())
        command = [str(settings.executable), 'parse', str(parse_path), '--tier', tier, '--format', 'zip', '-o', str(archive)]
        with (directory / 'parse.log').open('wb') as log:
            process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            try:
                status = process.wait(timeout=settings.timeout)
            except subprocess.TimeoutExpired:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
                else:
                    process.kill()
                process.wait()
                raise DocumentError('timeout', '本地解析超时，请检查任务日志后再处理。') from None
        if status:
            raise DocumentError('parser_failed', '本地解析失败，请检查任务日志。')
        if sha256(path.read_bytes()).hexdigest() != digest:
            raise DocumentError('integrity', '原件在解析期间发生变化。')
        from .release_files import write_json
        write_json(complete, {'source_sha256': digest, 'zip_sha256': sha256(archive.read_bytes()).hexdigest()})
    data = load_structured(archive)
    units, warnings = [], []
    for page in data.get('pages', []):
        for index, block in enumerate(page.get('blocks', []), 1):
            text = block.get('content', '')
            if not isinstance(text, str) or not text.strip():
                continue
            if block.get('type') == 'table' and '<table' in text.lower():
                text, _ = table_rows(text)
            locator = ({'kind': 'image', 'frame': page['page_idx'] + 1, 'block': index,
                        'bbox': block.get('bbox')} if kind in IMAGE_FORMATS else
                       {'kind': 'parsed_block', 'block': len(units) + 1})
            units.append({'unit_id': f'u{len(units) + 1}', 'text': text.strip(), 'locator': locator,
                          'section': '图片识别' if kind in IMAGE_FORMATS else '原生格式解析', 'kind': block.get('type', 'text')})
    if not units:
        raise DocumentError('empty', '未提取到可用文字。')
    warnings.append('OCR 或格式转换结果未经人工核对，关键表格及数值请查看原件。')
    if kind in LEGACY_FORMATS:
        warnings.append('此格式目前按解析文本块定位，未恢复原生段落或单元格坐标。')
    return units, warnings, str(directory)


def parse_non_pdf(path, settings, kind):
    if kind in IMAGE_FORMATS | LEGACY_FORMATS:
        return parse_other_local(path, settings, kind)
    units, warnings = read_native(path, kind)
    return units, warnings, 'native-local'


def native_chunks(units, document, *, max_characters=1600):
    chunks, group = [], []
    def flush():
        if not group:
            return
        text, spans, locators = '', [], []
        for item, start, end in group:
            part = item['text'][start:end]
            left = len(text)
            text += ('\n\n' if text else '') + part
            left += 2 if left else 0
            spans.append({'unit_id': item['unit_id'], 'char_start': start, 'char_end': end,
                          'chunk_start': left, 'chunk_end': left + len(part), 'locator': item['locator']})
            if item['locator'] not in locators:
                locators.append(item['locator'])
        identity = [DOCUMENT_ADAPTER_VERSION, document['source_sha256'], spans, text]
        chunks.append({**{key: document.get(key) for key in METADATA},
            'chunk_id': sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            'text': text, 'pdf_pages': [], 'page_start': None, 'page_end': None,
            'source_format': document['source_format'], 'source_locators': locators, 'source_spans': spans,
            'section': group[0][0].get('section', '正文')[:512], 'chapter': group[0][0].get('section', '正文')[:512],
            'section_id': f'native:section:{len(chunks) + 1}', 'article_id': None,
            'chunk_kind': 'table' if any(item.get('kind') == 'table' for item, _, _ in group) else 'text',
            'parsing_method': 'native_document' if document['source_format'] not in IMAGE_FORMATS | LEGACY_FORMATS else 'mineru',
            'parser_version': DOCUMENT_ADAPTER_VERSION, 'strategy_version': DOCUMENT_ADAPTER_VERSION,
            'related_chunk_ids': [], 'parsing_warnings': document.get('parsing_warnings', [])})
        group.clear()
    for item in units:
        validate_locator(item['locator'])
        for start in range(0, len(item['text']), max_characters):
            end = min(start + max_characters, len(item['text']))
            if group and (len(group) >= 12 or group[0][0].get('section') != item.get('section')
                          or sum(right - left + 2 for _, left, right in group) + end - start > max_characters):
                flush()
            group.append((item, start, end))
    flush()
    return chunks
