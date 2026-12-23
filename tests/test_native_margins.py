from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
from src.native_margins import add_native_margins
from src.mineru_parser import structured_pages,mineru_chunks
from src.atomic_evidence import bind_quote


def native_pdf(path):
    writer=PdfWriter();page=writer.add_blank_page(width=600,height=800)
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),
                           NameObject('/BaseFont'):NameObject('/Helvetica')})
    page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
    stream=DecodedStreamObject();stream.set_data(b'BT /F1 12 Tf 40 400 Td (Retained body) Tj ET BT /F1 12 Tf 40 20 Td (Revision 2026-07) Tj ET')
    page[NameObject('/Contents')]=stream
    with path.open('wb') as output:writer.write(output)


class NativeMarginsTests(TestCase):
    def test_native_content_stream_limit_keeps_the_existing_body(self):
        with TemporaryDirectory() as temp:
            path=Path(temp)/'guide.pdf';native_pdf(path)
            pages=structured_pages({'pages':[{'page_idx':0,'blocks':[{'type':'text','content':'Retained body'}]}]},path.name,'a'*64)
            output=add_native_margins(pages,path,max_content_stream_bytes=1)
            self.assertEqual(output[0]['text'],'Retained body')
            self.assertEqual(output[0]['native_margin_status'],'skipped_native_stream_limit')

    def test_optional_native_read_failure_preserves_mineru_body(self):
        from pypdf.errors import PdfReadError
        pages=structured_pages({'pages':[{'page_idx':0,'blocks':[{'type':'text','content':'已解析的可靠正文'}]}]},'scan.pdf','a'*64)
        with patch('src.native_margins.PdfReader',side_effect=PdfReadError('Unavailable text layer')):
            output=add_native_margins(pages,'scan.pdf')
        self.assertEqual(output[0]['text'],pages[0]['text'])
        self.assertEqual(output[0]['native_margin_status'],'unavailable_native_text')

    def test_missing_margin_survives_as_separate_evidence_on_its_real_page(self):
        with TemporaryDirectory() as temp:
            path=Path(temp)/'guide.pdf';native_pdf(path)
            original=structured_pages({'pages':[{'page_idx':0,'blocks':[{'type':'text','content':'Retained body'}]}]},path.name,'a'*64)
            pages=add_native_margins(original,path)
            chunks=mineru_chunks(pages,{'source_file':path.name,'source_sha256':'a'*64})
            self.assertEqual(len(chunks),2)
            self.assertEqual(chunks[0]['text'],'Retained body')
            self.assertEqual(chunks[1]['text'],'Revision 2026-07')
            self.assertEqual(chunks[1]['pdf_pages'],[1])
            quote=bind_quote({'E01':chunks[1]},{'evidence_id':'E01'})
            self.assertEqual(quote['quote'],'Revision 2026-07')
            self.assertEqual(original[0]['text'],'Retained body')
            self.assertEqual(add_native_margins(pages,path)[0]['text'],pages[0]['text'])

    def test_existing_native_margin_is_not_duplicated_and_body_is_not_added(self):
        with TemporaryDirectory() as temp:
            path=Path(temp)/'guide.pdf';native_pdf(path)
            pages=structured_pages({'pages':[{'page_idx':0,'blocks':[{'type':'text','content':'Revision 2026-07'}]}]},path.name,'a'*64)
            result=add_native_margins(pages,path)
            self.assertEqual(result[0]['text'],'Revision 2026-07')
            self.assertEqual(result[0]['native_margin_characters'],0)
