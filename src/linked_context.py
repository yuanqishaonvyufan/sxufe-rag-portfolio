"""Expand explicit in-document references while retaining original chunk identity."""


def expand_linked_context(hits, originals, *, limit=10, max_links=4):
    context=[]; seen=set(); followed=[]
    # Prioritize primary retrieval, then a bounded number of explicitly linked sources.
    for hit in hits['context']:
        if hit['chunk']['chunk_id'] not in seen:
            context.append(hit);seen.add(hit['chunk']['chunk_id'])
        for cid in hit['chunk'].get('related_chunk_ids',[]):
            linked=originals.get(cid)
            if (linked is None or cid in seen or len(followed)>=max_links
                    or linked['document_id']!=hit['chunk']['document_id']):continue
            context.append({'chunk':linked,'rank':None,'origin':'document_structure'})
            seen.add(cid);followed.append(cid)
        if len(context)>=limit:break
    return {**hits,'context':context[:limit], 'linked_context_ids':followed}


def expand_short_document_context(hits, originals, *, limit=20, max_document_bytes=12_288):
    """Read the top source completely when its original text fits a bounded byte budget."""
    if not hits['context']:
        return hits
    document_id=hits['context'][0]['chunk']['document_id']
    parent=[chunk for chunk in originals.values() if chunk['document_id']==document_id]
    size=sum(len(chunk.get('text','').encode('utf-8')) for chunk in parent)
    if not parent or len(parent)>limit or size>max_document_bytes:
        return hits
    present={hit['chunk']['chunk_id'] for hit in hits['context']}
    added=[{'chunk':chunk,'rank':None,'origin':'short_parent_document'}
           for chunk in parent if chunk['chunk_id'] not in present]
    context=hits['context']+added
    if len(context)>limit:
        same=[hit for hit in context if hit['chunk']['document_id']==document_id]
        other=[hit for hit in context if hit['chunk']['document_id']!=document_id]
        context=same+other
    return {**hits,'context':context[:limit],
            'short_document_context':{'document_id':document_id,'utf8_bytes':size,
                                      'added_chunks':[hit['chunk']['chunk_id'] for hit in added]}}
