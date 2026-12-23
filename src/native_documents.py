"""Read native structure with stable paragraph/slide/cell/line locations."""
import csv
import io
import re
from html.parser import HTMLParser
from pathlib import Path

from .document_formats import DocumentError, decode_text

NATIVE_VERSION = 'native-documents-v2'


def unit(text, locator, *, section='', kind='text', **extra):
    return {'text': str(text).strip(), 'locator': locator, 'section': section or '正文', 'kind': kind, **extra}


def word_units(path, warnings):
    from docx import Document
    from docx.text.paragraph import Paragraph
    document = Document(path)
    if document.inline_shapes:
        warnings.append('Word 内嵌图片未做 OCR，图片中的文字可能缺失。')
    if document.part._element.xpath('.//w:ins | .//w:del | .//w:txbxContent'):
        warnings.append('Word 含修订记录或文本框，当前未完整展开这些内容。')
    heading, paragraph, table = [], 0, 0
    for item in document.iter_inner_content():
        if isinstance(item, Paragraph):
            paragraph += 1
            match = re.match(r'Heading (\d+)', item.style.name if item.style else '')
            if match:
                level = int(match[1])
                heading = heading[:level - 1] + [item.text]
            yield unit(item.text, {'kind': 'paragraph', 'paragraph': paragraph}, section=' / '.join(heading))
        else:
            table += 1
            for row_number, row in enumerate(item.rows, 1):
                groups = {}
                for column, cell in enumerate(row.cells, row.grid_cols_before + 1):
                    if cell._tc not in groups:
                        groups[cell._tc] = [column, column, cell.text]
                    else:
                        groups[cell._tc][1] = column
                values = ' | '.join(f'列{first}' + (f'至{last}' if last != first else '') + f'={text}'
                                    for first, last, text in groups.values())
                if any(cell.tables for cell in row.cells):
                    warnings.append('Word 含嵌套表格，当前未展开嵌套内容。')
                yield unit(values, {'kind': 'word_table', 'table': table, 'row': row_number},
                           section=' / '.join(heading), kind='table')
    for number, section in enumerate(document.sections, 1):
        for part in ('header', 'footer'):
            container = getattr(section, part)
            if number > 1 and container.is_linked_to_previous:
                continue
            for index, paragraph in enumerate(container.paragraphs, 1):
                yield unit(paragraph.text, {'kind': 'paragraph', 'paragraph': index, 'part': part, 'section': number},
                           section=f'第{number}节' + ('页眉' if part == 'header' else '页脚'))
    if document.part._element.xpath('.//w:footnoteReference | .//w:endnoteReference'):
        warnings.append('Word 含脚注或尾注，当前未展开注释正文。')


def slide_units(path, warnings):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    presentation = Presentation(path)
    def shapes(items):
        for shape in items:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from shapes(shape.shapes)
            else:
                yield shape
    for number, slide in enumerate(presentation.slides, 1):
        title = slide.shapes.title.text if slide.shapes.title else f'幻灯片 {number}'
        for shape in shapes(slide.shapes):
            locator = {'kind': 'slide', 'slide': number, 'shape': shape.shape_id}
            if shape.has_text_frame:
                yield unit(shape.text, locator, section=title)
            elif shape.has_table:
                for index, row in enumerate(shape.table.rows, 1):
                    text = ' | '.join(f'列{i}={cell.text}' for i, cell in enumerate(row.cells, 1))
                    yield unit(text, {**locator, 'row': index}, section=title, kind='table')
            else:
                warnings.append('PPT 中的图片、图表或嵌入对象未转录，当前仅解析文字、表格和备注。')
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            if notes is not None:
                yield unit(notes.text, {'kind': 'slide_note', 'slide': number}, section=title)


def cell_text(value, number_format='General'):
    if value is None:
        return ''
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if type(value) in (int, float) and '%' in number_format:
        match = re.search(r'0\.([0#]+)%', number_format)
        return f'{value * 100:.{len(match[1]) if match else 0}f}%'
    if type(value) in (int, float) and any(symbol in number_format for symbol in ('¥', '￥', '$', '€', '元')):
        return f'{value} [单元格格式：{number_format}]'
    return str(value)


def spreadsheet_units(path, warnings):
    from openpyxl import load_workbook
    import zipfile
    with zipfile.ZipFile(path) as package:
        if any(name.startswith(('xl/drawings/', 'xl/charts/', 'xl/media/')) for name in package.namelist()):
            warnings.append('Excel 图片和图表未转录，当前解析工作表单元格。')
        if any(re.search(rb'<(?:[A-Za-z0-9_]+:)?mergeCell(?:\s|>)', package.read(name))
               for name in package.namelist() if name.startswith('xl/worksheets/') and name.endswith('.xml')):
            warnings.append('Excel 含合并单元格，跨行或跨列关系需要对照原文件核对。')
    source = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    cached = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in source:
            if sheet.sheet_state != 'visible':
                warnings.append(f'包含隐藏工作表“{sheet.title}”，已保留并标注来源。')
            if sheet.max_row * sheet.max_column > 200_000:
                raise DocumentError('limit_exceeded', '表格范围过大，请按工作表或区域拆分。')
            values_sheet = cached[sheet.title]
            for row, values_row in zip(sheet.iter_rows(), values_sheet.iter_rows(), strict=True):
                fields, cells = [], []
                for cell, cached_cell in zip(row, values_row, strict=True):
                    if cell.value is None:
                        continue
                    value = cached_cell.value if cell.data_type == 'f' else cell.value
                    text = cell_text(value, cell.number_format)
                    if cell.data_type == 'f':
                        warnings.append('Excel 公式未重新计算；显示的是保存时的缓存值，缺失缓存不当作零。')
                        text = (text or '无缓存结果') + f' [公式：{cell.value}；未重算]'
                    fields.append(f'{cell.coordinate}={text}')
                    cells.append({'coordinate': cell.coordinate, 'value': text, 'number_format': cell.number_format})
                if fields:
                    yield unit(' | '.join(fields), {'kind': 'sheet', 'sheet': sheet.title,
                        'range': f'{cells[0]["coordinate"]}:{cells[-1]["coordinate"]}'},
                        section=sheet.title, kind='table', cells=cells)
    finally:
        source.close()
        cached.close()


def delimited_units(path):
    from openpyxl.utils import get_column_letter
    reader = csv.reader(io.StringIO(decode_text(path.read_bytes())), delimiter='\t' if path.suffix.lower() == '.tsv' else ',')
    for number, values in enumerate(reader, 1):
        if not values or not any(values):
            continue
        if len(values) > 1024 or number > 200_000:
            raise DocumentError('limit_exceeded', '表格行列过多，请拆分后上传。')
        fields = ' | '.join(f'{get_column_letter(i)}{number}={value}' for i, value in enumerate(values, 1))
        yield unit(fields, {'kind': 'table_row', 'sheet': path.name,
                           'range': f'A{number}:{get_column_letter(len(values))}{number}'}, kind='table')


class HTMLUnits(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.units, self.skip, self.parts, self.line = [], 0, [], 1

    def flush(self):
        text = ' '.join(''.join(self.parts).split())
        if text:
            self.units.append(unit(text, {'kind': 'html', 'line_start': self.line}))
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'template'}:
            self.skip += 1
        if not self.skip and tag in {'p', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'br'}:
            self.flush()
            self.line = self.getpos()[0]
        elif not self.skip and tag in {'td', 'th'} and self.parts:
            self.parts.append(' | ')

    def handle_endtag(self, tag):
        if tag in {'script', 'style', 'template'} and self.skip:
            self.skip -= 1
        elif not self.skip and tag in {'p', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'h4'}:
            self.flush()

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data)


def text_units(path):
    heading = ''
    for number, line in enumerate(decode_text(path.read_bytes()).splitlines(), 1):
        match = re.match(r'^(#{1,6})\s+(.+)', line)
        if match:
            heading = match[2]
        yield unit(line, {'kind': 'lines', 'line_start': number, 'line_end': number}, section=heading)


def read_native(path, kind):
    path, warnings = Path(path), []
    if kind == 'docx':
        units = word_units(path, warnings)
    elif kind == 'pptx':
        units = slide_units(path, warnings)
    elif kind == 'xlsx':
        units = spreadsheet_units(path, warnings)
    elif kind in {'csv', 'tsv'}:
        units = delimited_units(path)
    elif kind in {'html', 'htm'}:
        parser = HTMLUnits()
        parser.feed(decode_text(path.read_bytes()))
        parser.flush()
        units = parser.units
    else:
        units = text_units(path)
    result, characters = [], 0
    for item in units:
        if not item['text']:
            continue
        characters += len(item['text'])
        if characters > 3_000_000 or len(result) >= 100_000:
            raise DocumentError('limit_exceeded', '提取文本过大，请拆分文件。')
        result.append({**item, 'unit_id': f'u{len(result) + 1}'})
    if not result:
        raise DocumentError('empty', '未提取到可用文字；扫描内容或内嵌图片需要 OCR。')
    return result, list(dict.fromkeys(warnings))
