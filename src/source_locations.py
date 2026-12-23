"""Typed non-PDF locations; PDF remains a physical-page source."""


def location_label(locator):
    kind = locator.get('kind')
    if kind == 'paragraph':
        part = {'header': '页眉', 'footer': '页脚'}.get(locator.get('part'))
        prefix = f"第{locator['section']}节{part} · " if part else ''
        return prefix + f"段落 {locator['paragraph']}"
    if kind == 'word_table':
        return f"表格 {locator['table']} · 第 {locator['row']} 行"
    if kind in {'sheet', 'table_row'}:
        return f"{locator.get('sheet', '表格')} · {locator['range']}"
    if kind in {'slide', 'slide_note'}:
        return f"幻灯片 {locator['slide']}" + (' · 备注' if kind == 'slide_note' else '')
    if kind == 'lines':
        return f"第 {locator['line_start']}–{locator['line_end']} 行"
    if kind == 'image':
        return f"图片帧 {locator.get('frame', 1)} · 区域 {locator['block']}"
    if kind == 'html':
        return f"HTML 第 {locator['line_start']} 行附近"
    return f"解析文本块 {locator.get('block', 1)}（非原始页码）"


def source_location_label(source):
    if source.get('source_format', 'pdf') == 'pdf':
        return 'PDF 物理页 ' + '、'.join(map(str, source.get('verified_pdf_pages') or source.get('pdf_pages', [])))
    locations = source.get('source_locators') or []
    return '；'.join(dict.fromkeys(location_label(item) for item in locations)) or '来源位置待核对'


def selected_locators(source, start, end):
    return [span['locator'] for span in source.get('source_spans', [])
            if 'locator' in span and span['chunk_start'] < end and span['chunk_end'] > start]


def validate_locator(locator):
    if not isinstance(locator, dict):
        raise ValueError('Invalid source locator')
    required = {'paragraph': ('paragraph',), 'word_table': ('table', 'row'),
                'slide': ('slide', 'shape'), 'slide_note': ('slide',),
                'lines': ('line_start', 'line_end'), 'html': ('line_start',),
                'image': ('frame', 'block'), 'parsed_block': ('block',)}
    kind = locator.get('kind')
    if kind in {'sheet', 'table_row'}:
        import re
        if not isinstance(locator.get('sheet'), str) or not re.fullmatch(r'[A-Z]+[1-9]\d*:[A-Z]+[1-9]\d*', locator.get('range', '')):
            raise ValueError('Invalid cell range locator')
    elif kind in required:
        if any(type(locator.get(key)) is not int or locator[key] < 1 for key in required[kind]):
            raise ValueError('Invalid source locator coordinates')
    else:
        raise ValueError('Unknown source locator kind')
    return locator
