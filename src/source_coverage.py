"""Bind a question-independent source inventory to an exhaustive relevance checklist."""
import re
from .citation_validator import AnswerFormatError
from .atomic_schema import MAX_REQUIREMENTS


def coverage_items(context, inventory):
    hints = {row['evidence_id']: row['propositions']
             for row in (inventory or {}).get('source_plans', [])}
    return [{'item_id': f'{eid}.I{index}', 'evidence_id': eid, 'source_hint': text}
            for eid, source in context.items()
            for index, text in enumerate(hints.get(eid) or [source['text']], 1)]


def selected_requirements(plan, items):
    expected = {item['item_id']: item for item in items}
    checks = plan['item_checks']
    identifiers = [check['item_id'] for check in checks]
    if len(identifiers) != len(expected) or set(identifiers) != set(expected):
        raise AnswerFormatError('Source coverage checklist is incomplete or duplicated')
    selected = [row for row in checks if row['include']]
    if len(selected) > MAX_REQUIREMENTS or any(not 1 <= len(row['label']) <= 160 for row in selected):
        raise AnswerFormatError('Source coverage exceeds the bounded answer scope')
    requirements, guides = [], []
    for index, row in enumerate(selected, 1):
        requirement = {'requirement_id': f'P{index}', 'label': row['label']}
        requirements.append(requirement)
        guides.append({**requirement, **expected[row['item_id']]})
    return requirements, guides


def focused_sources(sources, guides):
    """Select whole original chunks; never replace evidence with generated summaries."""
    selected = {row['evidence_id'] for row in guides or []}
    focused = [source for source in sources if source['evidence_id'] in selected]
    return focused or sources


def complete_source_guides(context, inventory, requirements, guides):
    """Keep selected chunks and small explicit sibling groups intact during compression."""
    if not guides:
        return requirements, guides
    selected = {row['evidence_id'] for row in guides}
    families = {(source['source_file'], tuple(source.get('section_path', [])[:-1]))
                for eid, source in context.items() if eid in selected and len(source.get('section_path') or []) > 1}
    family_counts = {}
    for source in context.values():
        path = source.get('section_path') or []
        key = (source['source_file'], tuple(path[:-1]))
        family_counts[key] = family_counts.get(key, 0) + 1
    for eid, source in context.items():
        path = source.get('section_path') or []
        key = (source['source_file'],tuple(path[:-1]))
        if len(path)>1 and key in families and family_counts[key] <= 4:
            selected.add(eid)
    hints = {row['evidence_id']: row['propositions'] for row in (inventory or {}).get('source_plans', [])}
    rows, targets = [], []
    entries=[(eid,source,hints.get(eid) or [source['text']])
             for eid,source in context.items() if eid in selected]
    group_size = 1
    while sum((len(values)+group_size-1)//group_size for _,_,values in entries)>MAX_REQUIREMENTS:
        group_size+=1
    for eid, source, values in entries:
        label = (source.get('section') or source.get('article_id') or '相关原文')[:100]
        for offset in range(0,len(values),group_size):
            requirement={'requirement_id':f'S{len(rows)+1}','label':label+'中与问题相关的规定'}
            rows.append(requirement)
            targets.append({**requirement,'evidence_id':eid,
                            'source_hint':'\n'.join(values[offset:offset+group_size]),
                            'parts':[part.strip() for part in re.split(r'[，,；;。\n]+',
                                '\n'.join(values[offset:offset+group_size])) if part.strip()],
                            'unverified_navigation_only':True})
    return rows, targets
