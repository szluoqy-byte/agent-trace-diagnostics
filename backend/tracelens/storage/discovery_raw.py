"""Bind checked raw observations to a release without copying full traces into its snapshot."""

import json
from collections import Counter, defaultdict
from functools import partial

from tracelens.quality import call_evidence
from tracelens.quality.observations import profile
from tracelens.storage.tasks import review_input
from tracelens.workflows.discovery import segments
from tracelens.workflows.discovery.incremental import fingerprint
from tracelens.workflows.discovery.raw import digest


def read(db, trace_id):
    row = db.execute('SELECT data FROM traces WHERE id=?', (trace_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def include(db, scope, agent, *, assist=True):
    sources, rows = [], []
    roots = {s['trace_id']: s for s in agent['samples']}
    for record in scope['records']:
        if record.get('reason') == 'unknown_agent':
            continue
        tid = record['trace_id']
        root = roots.get(tid)
        data = read(db, tid)
        if assist:
            rows.append({'id': tid, 'outcome': record['outcome'], '_profile': profile(data)})
            if root:
                step = call_evidence.original_step(root, data, partial(review_input, db, root['job_id']))
                if step is not None:
                    root['original_step'] = step
        steps = sum(bool(m.get('content', '').strip()) for m in data.get('messages', []))
        if not steps:
            if not root:
                record['reason'] = 'empty_trace'
            continue
        anchor = fingerprint(root) if root else None
        windows = segments.window_count(steps, segments.SUPPLEMENT_STEPS if root else segments.STEP_LIMIT)
        sources.append({'trace_id': tid, 'title': record['title'], 'digest': digest(data, anchor),
                        'outcome': record['outcome'], 'ref': 'R' + str(len(sources) + 1),
                        **({'planned_windows': windows} if windows > 1 else {}),
                        **({'diagnosis_digest': anchor} if root else {})})
        if root:
            # Preserve the diagnosis and its review link. Only one execution enters the denominator.
            record['supplement'] = True
            continue
        # Do not accidentally link to, or send the contents of, a superseded diagnosis.
        record.update(source='raw', job_id=None, review_id=None, task_id=None, task_name=None,
                      earlier_review=False, using_previous=False, raw_reason=record.pop('reason'))
    if assist:
        agent['call_evidence'] = call_evidence.collect(rows)
    agent['raw_sources'] = sources
    raw_only = sum('diagnosis_digest' not in src for src in sources)
    agent['count'] += raw_only
    scope['included'] += raw_only
    scope['exclusions'] = dict(Counter(r['reason'] for r in scope['records'] if r.get('reason')))


def reuse(agent, old, mode):
    previous = {s['trace_id']: s for s in old.get('raw_sources', [])}
    cached = defaultdict(list)
    for sample in old.get('samples', []):
        if sample['source'] == 'raw':
            cached[sample['trace_id']].append(sample)
    for src in agent.get('raw_sources', []):
        tid = src['trace_id']
        past = previous.get(tid, {})
        # A second matching execution may expose a previously missed action. Re-read only
        # newly relevant windows. Changing the prevalence alone never invalidates extraction.
        current = {e['key'] for e in agent.get('call_evidence', {}).get(tid, [])[:4]}
        seen = {e['key'] for e in old.get('call_evidence', {}).get(tid, [])[:4]}
        # Upgrade sampled long executions once. Existing task snapshots and
        # short-execution digests remain valid for history and retries.
        sampled = 'planned_windows' in src and not past.get('window_count')
        if mode == 'rebuild' or sampled or past.get('digest') != src['digest'] or current - seen:
            src['pending'] = True
            continue
        src.update(control=past.get('control'), excerpted=past.get('excerpted', False))
        if 'window_count' in past:
            src['window_count'] = past['window_count']
        if 'fusion' in past:
            src['fusion'] = past['fusion']
        for sample in cached[tid]:
            agent['samples'].append({**sample, 'id': f"{src['ref']}-{sample['slot']}", 'title': src['title']})


def materialize(scope, results, *, partial=False):
    """Merge observations once on success. Leave failed jobs resumable, including checked empty results."""
    for agent in scope['agents']:
        if not agent.get('raw_sources'):
            continue
        completed = results[agent['key']].pop('observations', {})
        for src in agent['raw_sources']:
            if partial and src['trace_id'] not in completed:
                continue
            if partial and src.get('diagnosis_digest') and 'fusion' not in completed[src['trace_id']]:
                continue
            if src.pop('pending', None):
                item = completed[src['trace_id']]
                agent['samples'].extend(item['samples'])
                src.update(control=item['control'], excerpted=item['excerpted'])
                if 'window_count' in item:
                    src['window_count'] = item['window_count']
                if 'fusion' in item:
                    src['fusion'] = item['fusion']
        describe(scope, agent)


def describe(scope, agent):
    sources = {s['trace_id']: s for s in agent.get('raw_sources', [])}
    observations = defaultdict(list)
    for sample in agent['samples']:
        if sample['source'] == 'raw':
            observations[sample['trace_id']].append(sample)
    for record in scope['records']:
        tid = record['trace_id']
        if tid in sources and not sources[tid].get('pending'):
            items = observations[tid]
            record.update(observations=len(items), excerpted=sources[tid]['excerpted'])
            if 'window_count' in sources[tid]:
                record['window_count'] = sources[tid]['window_count']
            if record.get('supplement'):
                record['fusion'] = sources[tid].get('fusion', [])
            elif items:
                record.update(step=items[0]['step'], summary=items[0]['summary'])
