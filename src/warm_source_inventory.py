"""Extract source-only hints once during ingestion, never from questions or gold answers."""
import argparse
import json
from hashlib import sha256
from pathlib import Path
from .atomic_schema import INVENTORY_VERSION
from .atomic_web_qa import messages_for,model_sources
from .context_builder import build_context
from .llm_client import make_generation_client
from .source_inventory import SourceInventoryClient
from .web_corpus import active_web_corpus,release_corpus
from .web_rag import load_api_key


def warm(root,release,report):
    if report.exists() or report.with_suffix('.started.json').exists():raise FileExistsError('Warm run exists; inspect it instead of duplicating')
    corpus=active_web_corpus(root)
    if release:
        manifest=json.loads((root/'knowledge_base/releases'/release/'manifest.json').read_text(encoding='utf-8'))
        corpus=release_corpus(root,release,manifest['corpus_sha256'])
    for doc in corpus.catalog()['documents']:
        if sha256(corpus.pdf_path(doc).read_bytes()).hexdigest()!=doc['source_sha256']:raise ValueError('Original source changed')
    report.parent.mkdir(parents=True,exist_ok=True)
    report.with_suffix('.started.json').write_text(json.dumps({'release':release,'automatic_retry':False}),encoding='utf-8')
    inventory=SourceInventoryClient(make_generation_client(load_api_key(root),approved=True,schema_version=INVENTORY_VERSION),root/'outputs/source_inventory')
    results=[];chunks=corpus.chunks()
    for offset in range(0,len(chunks),4):
        context=build_context([{'chunk':c} for c in chunks[offset:offset+4]],top_k=4)
        sources=[{**s,'chunk_id':context[s['evidence_id']]['chunk_id']} for s in model_sources(context)]
        response=inventory.generate(messages_for('system_prompt_source_inventory_v1.md',{'evidence':sources}))
        results.append({'chunks':[s['chunk_id'] for s in sources],'provider_requests':response.provider_requests,
                        'input_tokens':response.input_tokens,'output_tokens':response.output_tokens,'cache_hits':response.cache_hits})
        print(min(offset+4,len(chunks)),'/',len(chunks),'sources; requests',response.provider_requests,flush=True)
    result={'release':release,'corpus_sha256':corpus.fingerprint,'chunks':len(chunks),
            'question_or_gold_inputs':False,'batches':results,
            'provider_requests':sum(r['provider_requests'] for r in results),
            'input_tokens':sum(r['input_tokens'] for r in results),'output_tokens':sum(r['output_tokens'] for r in results)}
    report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='batches'}),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--release');parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args();warm(Path(__file__).resolve().parents[1],args.release,args.report.resolve())
