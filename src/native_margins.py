"""Recover omitted native PDF margin text without OCR or semantic interpretation."""
import re
import unicodedata
from copy import deepcopy
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from .pdf_parser import text_statistics


def normalized(text):
    return ''.join(c.casefold() for c in unicodedata.normalize('NFKC',text) if c.isalnum())


def add_native_margins(pages, path, *, margin_fraction=.1, max_page_characters=2000,
                      max_content_stream_bytes=8*1024*1024):
    """Append missing header/footer strings as separately located original text."""
    output=deepcopy(pages)
    try:
        native_pages=list(PdfReader(path).pages)
    except PdfReadError:
        for parsed in output:parsed['native_margin_status']='unavailable_native_text'
        return output
    if len(native_pages)!=len(output):
        raise ValueError('Native PDF page count differs from the parsed source')
    for page, parsed in zip(native_pages,output):
        if page.rotation:
            parsed['native_margin_status']='skipped_rotated_native_coordinates'
            continue
        try:
            content_stream=page.get_contents()
            if content_stream is not None and len(content_stream.get_data())>max_content_stream_bytes:
                parsed['native_margin_status']='skipped_native_stream_limit'
                continue
        except PdfReadError:
            parsed['native_margin_status']='unavailable_native_text'
            continue
        bottom,top=float(page.mediabox.bottom),float(page.mediabox.top)
        border=(top-bottom)*margin_fraction
        known=normalized(parsed['text']);missing=[]
        def visitor(text,cm,tm,font,size):
            y=tm[4]*cm[1]+tm[5]*cm[3]+cm[5]
            if not bottom<=y<=top or bottom+border<y<top-border:
                return
            for line in text.splitlines():
                value=line.strip();key=normalized(value)
                if not 4<=len(key)<=500 or key.isdigit() or key in known:
                    continue
                # Ignore formatting-only variants already represented by the main parser.
                grams=[key[i:i+4] for i in range(len(key)-3)]
                if sum(g in known for g in grams)/len(grams)>=.85:
                    continue
                if any(key==normalized(item) for item in missing):
                    continue
                missing.append(value)
        try:
            page.extract_text(visitor_text=visitor)
        except PdfReadError:
            parsed['native_margin_status']='unavailable_native_text'
            continue
        content='\n'.join(missing)
        if len(content)>max_page_characters:
            parsed['native_margin_status']='skipped_bounded_margin_limit'
            continue
        if content:
            start=len(parsed['text'])+(2 if parsed['text'] else 0)
            parsed['blocks'].append({'type':'native_margin','text':content,'bbox':None,
                'block_index':max((b['block_index'] for b in parsed['blocks']),default=-1)+1,
                'char_start':start,'char_end':start+len(content),'continues_prev':False,
                'heading_level':None,'annotation_count':0,'extraction_method':'pypdf_native_margin'})
            parsed['text']+=('\n\n' if parsed['text'] else '')+content
            parsed['layout_text']=parsed['text'];parsed['stats']=text_statistics(parsed['text'])
        parsed['native_margin_status']='checked'
        parsed['native_margin_characters']=len(content)
    return output
