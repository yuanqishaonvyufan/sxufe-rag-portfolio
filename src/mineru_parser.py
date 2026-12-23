"""Local, content-addressed MinerU Basic parsing in a short-lived process."""
import json
import os
import re
import subprocess
import zipfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .pdf_parser import text_statistics
from .table_text import table_rows
from .native_margins import add_native_margins

PARSER_VERSION = "mineru-4.3.0-basic-adapter-v8"
RAW_CACHE_VERSION = "mineru-4.3.0-basic-adapter-v1"


@dataclass(frozen=True)
class MinerUSettings:
    executable: Path
    home: Path
    cache: Path
    timeout: int = 600

    @classmethod
    def from_environment(cls, root):
        local = Path(root) / "outputs/mineru_runtime.json"
        config = json.loads(local.read_text(encoding="utf-8")) if local.exists() else {}
        executable = os.environ.get("SXUFE_MINERU_EXECUTABLE") or config.get("executable")
        home = os.environ.get("SXUFE_MINERU_HOME") or config.get("home")
        if not executable or not home:
            raise ValueError("Configure SXUFE_MINERU_EXECUTABLE and SXUFE_MINERU_HOME for local parsing")
        return cls(Path(executable), Path(home), Path(root) / "data/processed/mineru_cache")


def load_structured(archive):
    with zipfile.ZipFile(archive) as result:
        names = [n for n in result.namelist() if n.rsplit("/", 1)[-1] == "structured_content.json"]
        if len(names) != 1 or result.getinfo(names[0]).file_size > 100_000_000:
            raise ValueError("Invalid MinerU structured output")
        return json.loads(result.read(names[0]))


def parse_local(path, settings):
    path = Path(path)
    digest = sha256(path.read_bytes()).hexdigest()
    directory = settings.cache / sha256(f"{digest}:{RAW_CACHE_VERSION}:all:auto".encode()).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    complete, archive = directory / "manifest.json", directory / "result.zip"
    if complete.exists():
        manifest = json.loads(complete.read_text(encoding="utf-8"))
        if manifest["source_sha256"] != digest or manifest["zip_sha256"] != sha256(archive.read_bytes()).hexdigest():
            raise ValueError("MinerU cache integrity mismatch")
        return add_native_margins(structured_pages(load_structured(archive), path.name, digest),path), directory
    marker = directory / "started.json"
    with marker.open("x", encoding="utf-8") as stream:
        json.dump({"source_sha256": digest, "status": "in_flight", "automatic_retry": False}, stream)
    env = os.environ.copy()
    env.update(MINERU_HOME=str(settings.home), MINERU_MODEL_SOURCE="local", MINERU_MODEL_SMALL_BACKEND="onnx",
               MINERU_UPDATE_CHECK_ENABLED="false", HF_HUB_OFFLINE="1", PYTHONUTF8="1")
    command = [str(settings.executable), "parse", str(path), "--pages", "all", "--tier", "basic",
               "--ocr-mode", "auto", "--format", "zip", "-o", str(archive)]
    with (directory / "parse.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        try:
            status = process.wait(timeout=settings.timeout)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
            else:
                process.kill()
            raise TimeoutError("Local MinerU parse timed out; inspect cache before a deliberate retry") from None
    if status:
        raise RuntimeError("Local MinerU parse failed; inspect the local parse log")
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Source changed during parsing")
    pages = structured_pages(load_structured(archive), path.name, digest)
    manifest = {"source_sha256": digest, "parser_version": PARSER_VERSION, "page_count": len(pages),
                "zip_sha256": sha256(archive.read_bytes()).hexdigest(), "execution": "local_process_exit"}
    complete.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return add_native_margins(pages,path), directory


def structured_pages(data, filename, digest):
    pages = []
    table_headers=None
    for expected, page in enumerate(data["pages"]):
        if page["page_idx"] != expected:
            raise ValueError("MinerU output must contain all physical pages in order")
        blocks, parts, offset = [], [], 0
        for index, block in enumerate(page.get("blocks", [])):
            content = block.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            content = content.strip()
            if block['type']=='table' and '<table' in content.lower():
                content,table_headers=table_rows(content,table_headers if block.get('continues_prev') else None)
            annotations = []
            for field in ('captions','footnotes'):
                values = block.get(field) or []
                annotations.append([v['content'].strip() for v in values if isinstance(v,dict) and isinstance(v.get('content'),str)])
            content = '\n'.join([*annotations[0],content,*annotations[1]])
            blocks.append({"type": block["type"], "text": content, "bbox": None if any(annotations) else block.get("bbox"),
                           "block_index": index, "char_start": offset, "char_end": offset + len(content),
                           "continues_prev": block.get("continues_prev", False),
                           "annotation_count":sum(map(len,annotations))})
            blocks[-1]['heading_level']=block.get('level')
            parts.append(content); offset += len(content) + 2
        text = "\n\n".join(parts)
        pages.append({"pdf_page": expected + 1, "text": text, "layout_text": text,
                      "stats": text_statistics(text), "blocks": blocks, "source_file": filename,
                      "document_id": digest, "source_sha256": digest,
                      "parsing_method": "mineru", "parser_version": PARSER_VERSION})
    if not pages:
        raise ValueError("No physical pages in MinerU output")
    return pages


def heading_depth(text, fallback=2):
    """Recover conventional numbered nesting when Basic assigns every title level 2."""
    if re.match(r'^第[零〇一二三四五六七八九十百0-9]+章',text):return 1
    if re.match(r'^(?:第[零〇一二三四五六七八九十百0-9]+条|[一二三四五六七八九十]+、|附[表录])',text):return 2
    if re.match(r'^[（(][一二三四五六七八九十0-9]+[）)]',text):return 3
    if re.match(r'^\d+[.．、]',text):return 3
    return fallback if type(fallback) is int and 1<=fallback<=6 else 2


def mineru_chunks(pages, document, *, max_characters=1800):
    """Split at titles/block boundaries, retain whole tables and physical locations."""
    import re
    chunks, group = [], []
    heading, article = document.get("title", document["source_file"]), None
    heading_stack=[]

    def flush():
        nonlocal group
        if not group:
            return
        text = "\n\n".join(b["text"] for _, b in group)
        spans, offset = [], 0
        for number, block in group:
            spans.append({"pdf_page": number, "char_start": block["char_start"], "char_end": block["char_end"],
                          "chunk_start": offset, "chunk_end": offset + len(block["text"]), "bbox": block["bbox"]})
            offset += len(block["text"]) + 2
        physical = sorted({number for number, _ in group})
        sid = f"mineru:section:{len(chunks) + 1}"
        identity = [PARSER_VERSION, document["source_sha256"], spans, text]
        base = {k: document.get(k) for k in ("document_id", "source_file", "source_sha256", "document_type",
            "document_title", "policy_version", "version_status", "applicable_cohort", "issue_date", "effective_status",
            "effective_status_note", "attachment_status", "version", "notice_context", "date_events")}
        chunks.append({**base, "chunk_id": sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            "text": text, "pdf_pages": physical, "page_start": min(physical), "page_end": max(physical),
            "section_id": sid, "section": heading, "chapter": heading, "article_id": article,
            "section_path":[label for _,label in heading_stack],
            "chunk_kind": "table" if any(b["type"] == "table" for _, b in group) else "text",
            "source_spans": spans, "strategy_version": PARSER_VERSION, "parsing_method": "mineru",
            "parser_version": PARSER_VERSION, "table_cell_status": "machine_parsed_unverified"})
        group = []

    for page in pages:
        expanded=[]
        for block in page['blocks']:
            if block['type']=='table' and len(block['text'])>1100:
                offset=block['char_start']
                for line in block['text'].splitlines(keepends=True):
                    text=line.rstrip('\r\n')
                    if text:expanded.append({**block,'text':text,'char_start':offset,'char_end':offset+len(text),
                                              'continues_prev':False,'table_fragment':block['block_index']})
                    offset+=len(line)
            else:expanded.append(block)
        for block in expanded:
            if block['type']=='native_margin':
                flush()
                previous=heading,article,heading_stack
                heading=f'PDF物理第{page["pdf_page"]}页页边文字'
                article,heading_stack=None,[]
                group=[(page['pdf_page'],block)]
                flush()
                heading,article,heading_stack=previous
                continue
            title = block["type"] in {"paragraph_title", "title", "header"}
            short_numbered=(len(block['text'])<=40 and not re.search(r'[。；;]',block['text'])
                            and re.match(r'^\d+[.．、]\s*\D',block['text']))
            title=title or bool(short_numbered)
            match = re.match(r"^(第[零〇一二三四五六七八九十百0-9]+条)", block["text"])
            continued_table = block["type"] == "table" and block["continues_prev"] and group and group[-1][1]["type"] == "table"
            same_fragment = (group and 'table_fragment' in block and page['pdf_page']==group[-1][0]
                             and block['table_fragment']==group[-1][1].get('table_fragment'))
            if title or match:
                if any(b['type'] not in {'paragraph_title','title','header'} for _,b in group):flush()
                heading = block["text"]
                article = match[1] if match else None
                depth=heading_depth(heading,block.get('heading_level'))
                while heading_stack and heading_stack[-1][0]>=depth:heading_stack.pop()
                heading_stack.append((depth,article or heading))
            header_only=group and all(b['type'] in {'paragraph_title','title','header'} for _,b in group)
            if group and not header_only and not continued_table and (((block["type"] == "table" or group[-1][1]["type"] == "table") and not same_fragment)
                    or sum(len(b["text"]) for _, b in group) + len(block["text"]) > (1100 if same_fragment else max_characters)):
                flush()
            group.append((page["pdf_page"], block))
    flush()
    # Follow explicit in-document table references, never a question or gold label.
    labels={}
    for chunk in chunks:
        for label in re.findall(r'附表\s*[0-9一二三四五六七八九十]+',chunk['section'] or ''):
            label=re.sub(r'\s+','',label)
            labels.setdefault(label,[]).append(chunk['chunk_id'])
    for chunk in chunks:
        related=[]
        for label in re.findall(r'附表\s*[0-9一二三四五六七八九十]+',chunk['text']):
            related.extend(labels.get(re.sub(r'\s+','',label),[]))
        chunk['related_chunk_ids']=[cid for cid in dict.fromkeys(related) if cid!=chunk['chunk_id']]
    families={}
    for chunk in chunks:
        path=chunk['section_path']
        if len(path)>1:families.setdefault(tuple(path[:-1]),[]).append(chunk['chunk_id'])
    for chunk in chunks:
        family=families.get(tuple(chunk['section_path'][:-1]),[]) if len(chunk['section_path'])>1 else []
        if 1<len(family)<=4:
            chunk['related_chunk_ids']=list(dict.fromkeys(chunk['related_chunk_ids']+[cid for cid in family if cid!=chunk['chunk_id']]))
    return chunks
