import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from src.mineru_parser import structured_pages, mineru_chunks, parse_local, MinerUSettings
from src.atomic_evidence import bind_quote


class MinerUParserTests(TestCase):
    def test_physical_pages_and_continued_table_are_preserved(self):
        data = {'pages': [
            {'page_idx': 0, 'blocks': [{'type': 'table', 'content': '<table><tr><td>类别</td><td>数值</td></tr><tr><td>甲</td><td>2</td></tr></table>', 'bbox': [0, 0, 1, 1]}]},
            {'page_idx': 1, 'blocks': [{'type': 'table', 'continues_prev': True, 'content': '<table><tr><td>乙</td><td>4</td></tr></table>', 'bbox': [0, 0, 1, .5]}]}]}
        pages = structured_pages(data, 'table.pdf', 'a'*64)
        chunks = mineru_chunks(pages, {'source_file': 'table.pdf', 'source_sha256': 'a'*64})
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]['pdf_pages'], [1, 2])
        self.assertIn('数值=4', chunks[0]['text'])
        for span in chunks[0]['source_spans']:
            expected = pages[span['pdf_page']-1]['text'][span['char_start']:span['char_end']]
            self.assertEqual(chunks[0]['text'][span['chunk_start']:span['chunk_end']], expected)

    def test_omitted_physical_page_rejected(self):
        with self.assertRaises(ValueError):
            structured_pages({'pages': [{'page_idx': 1, 'blocks': []}]}, 'x.pdf', 'a'*64)

    def test_table_caption_and_footnote_survive_with_exact_page_offsets(self):
        data={'pages':[{'page_idx':0,'blocks':[{'type':'table','content':'<table><tr><td>类别</td><td>数值</td></tr><tr><td>甲</td><td>2</td></tr></table>',
             'captions':[{'content':'表甲 分类结果'}],'footnotes':[{'content':'附注：临时成员不适用。'}]}]}]}
        pages=structured_pages(data,'x.pdf','a'*64)
        chunks=mineru_chunks(pages,{'source_file':'x.pdf','source_sha256':'a'*64})
        self.assertIn('表甲 分类结果',chunks[0]['text'])
        self.assertIn('附注：临时成员不适用。',chunks[0]['text'])
        span=chunks[0]['source_spans'][0]
        self.assertEqual(chunks[0]['text'],pages[0]['text'][span['char_start']:span['char_end']])

    def test_numbered_parent_heading_survives_and_small_sibling_family_is_linked(self):
        blocks=[{'type':'paragraph_title','content':'二、综合活动','level':2},
                {'type':'paragraph_title','content':'1.甲活动','level':2},
                {'type':'text','content':'完成甲活动获得相应记录。'},
                {'type':'text','content':'2.乙活动'},
                {'type':'text','content':'完成乙活动获得另一记录。'}]
        pages=structured_pages({'pages':[{'page_idx':0,'blocks':blocks}]},'x.pdf','a'*64)
        chunks=mineru_chunks(pages,{'source_file':'x.pdf','source_sha256':'a'*64})
        self.assertEqual(chunks[0]['section_path'],['二、综合活动','1.甲活动'])
        self.assertEqual(chunks[1]['section_path'],['二、综合活动','2.乙活动'])
        self.assertIn(chunks[1]['chunk_id'],chunks[0]['related_chunk_ids'])

    def test_incomplete_attempt_is_not_automatically_repeated(self):
        with TemporaryDirectory() as temp:
            root = Path(temp); pdf = root/'sample.pdf'; pdf.write_bytes(b'not-a-real-pdf')
            settings = MinerUSettings(root/'missing.exe', root, root/'cache')
            with patch('src.mineru_parser.subprocess.Popen', side_effect=OSError('missing')) as spawn:
                with self.assertRaises(OSError): parse_local(pdf, settings)
                with self.assertRaises(FileExistsError): parse_local(pdf, settings)
                self.assertEqual(spawn.call_count, 1)
            self.assertEqual(pdf.read_bytes(), b'not-a-real-pdf')
