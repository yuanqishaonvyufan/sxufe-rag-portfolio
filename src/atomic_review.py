"""Decode compact semantic decisions into the established internal validation model."""


def decode_review(payload):
    checks=[]
    for row in payload['checks']:
        supported=row['verdict']=='supported'
        checks.append({'fact_id':row['fact_id'],'entailed':supported,
            'contradicted':row['verdict']=='contradicted',
            'conditions_preserved':supported,'relevant':row['relevant'],'reason':row['verdict']})
    coverage=[]
    for row in payload['coverage']:
        status=row['status']
        coverage.append({'requirement_id':row['requirement_id'],'applicable':status!='not_applicable',
            'answered':status=='complete','recoverable':status=='needs_supplement',
            'fact_ids':row['fact_ids'],'reason':row.get('reason',status),
            'part_statuses':row.get('part_statuses',[])})
    return {'checks':checks,'coverage':coverage,'question_gaps':payload['question_gaps']}


def bind_coverage_sources(review, guides, facts):
    """A source target cannot be completed by facts citing a different source."""
    guides_by_id={row['requirement_id']:row for row in guides or []}
    targets={rid:row['evidence_id'] for rid,row in guides_by_id.items()}
    cited={fact['fact_id']:{c['evidence_id'] for c in fact['citations']} for fact in facts}
    rows=[]
    for row in review['coverage']:
        target=targets.get(row['requirement_id'])
        guide=guides_by_id.get(row['requirement_id'],{})
        parts=guide.get('parts',[])
        statuses=row.get('part_statuses',[])
        if len(parts)==len(statuses) and any(code==0 for code in statuses):
            row={**row,'missing_parts':[part for part,code in zip(parts,statuses) if code==0],
                 'evidence_ids':[target],
                 'reason':'missing_parts列出的分句尚未覆盖；结合其完整原文补答，不重复已回答事实。'}
        if target and row['answered'] and (not row['fact_ids'] or any(
                target not in cited.get(fid,set()) for fid in row['fact_ids'])):
            row={**row,'answered':False,'recoverable':True,
                 'reason':'覆盖绑定不一致：事实没有引用该覆盖项的原始来源。'}
        rows.append(row)
    return {**review,'coverage':rows}
