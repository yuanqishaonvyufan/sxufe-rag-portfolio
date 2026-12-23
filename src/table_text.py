"""Render HTML table relationships as searchable row text without policy-specific rules."""
from html.parser import HTMLParser


class TableReader(HTMLParser):
    def __init__(self):
        super().__init__(); self.rows=[]; self.row=None; self.cell=None

    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag=='tr':self.row=[]
        elif tag in {'td','th'}:
            self.cell={'parts':[], 'rowspan':min(500,max(1,int(attrs.get('rowspan','1')))),
                       'colspan':min(100,max(1,int(attrs.get('colspan','1'))))}
        elif tag=='br' and self.cell is not None:self.cell['parts'].append(' ')

    def handle_data(self, data):
        if self.cell is not None:self.cell['parts'].append(data)

    def handle_endtag(self, tag):
        if tag in {'td','th'} and self.cell is not None:
            self.cell['text']=' '.join(''.join(self.cell.pop('parts')).split())
            if self.row is not None:self.row.append(self.cell)
            self.cell=None
        elif tag=='tr' and self.row is not None:
            self.rows.append(self.row);self.row=None


def table_rows(html, previous_headers=None):
    parser=TableReader();parser.feed(html)
    matrix=[]; pending={}
    for raw in parser.rows:
        row={col:value for col,(value,remaining) in pending.items()}
        pending={col:(value,remaining-1) for col,(value,remaining) in pending.items() if remaining>1}
        col=0
        for cell in raw:
            while col in row:col+=1
            for pos in range(col,col+cell['colspan']):
                row[pos]=cell['text']
                if cell['rowspan']>1:pending[pos]=(cell['text'],cell['rowspan']-1)
            col+=cell['colspan']
        if row:matrix.append([row.get(i,'') for i in range(max(row)+1)])
    if not matrix:return html,previous_headers
    if previous_headers and any(len(row)!=len(previous_headers) for row in matrix):
        # OCR can change the grid at a page boundary. Do not invent header/value relationships.
        lines=['跨页表格列结构不一致，以下仅保留各行非空单元格的原顺序，不推断列名或跨页分类：']
        for raw in parser.rows:
            values=[cell['text'] for cell in raw if cell['text']]
            if values:lines.append('原表行：'+' | '.join(values))
        return '\n'.join(lines),previous_headers
    headers=previous_headers or matrix.pop(0)
    lines=[]
    for row in matrix:
        lines.append('；'.join(f'{headers[i] if i<len(headers) and headers[i] else "列"+str(i+1)}={value}'
                              for i,value in enumerate(row) if value))
    return '\n'.join(lines),headers
