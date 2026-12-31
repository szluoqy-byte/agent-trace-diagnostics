"""Build a stable partition over the release, re-evaluating only unresolved evidence."""

from collections import defaultdict

from tracelens.quality.call_evidence import project

from .grouping import FIELDS, bigrams
from .scope import clipped, source_version


def fingerprint(case):
    # Neither task/trace titles nor identifiers are model evidence. A new immutable
    # job with the same content only changes the link used to read the evidence.
    if case.get('source') == 'raw':
        prior = case.get('prior_request')
        # Preserve old fingerprints in the absence of an earlier constraint.
        constraint = [(prior['step'], prior['text'])] if prior else []
        return source_version([case['source_digest'], case.get('support_step'), case.get('support_quote'),
                               *constraint,
                               *(case.get(k) for k in FIELDS if k not in ('id', 'outcome_deviation'))])
    return source_version([(k, case.get(k, '')) for k in FIELDS if k not in ('id', 'outcome_deviation')])


def evidence_key(case):
    if case.get('source') == 'raw':
        return (case['trace_id'], case['slot'])
    return case['trace_id']


def by_trace(agent):
    return {evidence_key(s): s for s in agent.get('samples', [])}


def bindings(agent):
    return sorted((tid, fingerprint(s), s['job_id'], s.get('review_id')) for tid, s in by_trace(agent).items()
                  if s.get('source') != 'raw')


def members(agent, result):
    ids = {s['id']: evidence_key(s) for s in agent.get('samples', [])}
    return {g['issue_key']: (g, [ids[ref] for ref in g['member_ids']]) for g in result.get('groups', [])}


def related(unassigned, pending):
    """Recheck a bounded set of unresolved cases. Similarity never determines membership."""
    if not pending or not unassigned:
        return set()
    terms = [bigrams(c['summary']) for c in pending]
    ranked = []
    for case in unassigned:
        current = bigrams(case['summary'])
        if len(current) < 3:
            continue
        score = max(len(current & other) / len(current | other) for other in terms)
        if score >= .45:
            ranked.append((-score, evidence_key(case)))
    return {tid for _, tid in sorted(ranked, key=lambda x: (x[0], str(x[1])))[:10]}


def plan_update(agent, old, result, mode, keys):
    previous, current = by_trace(old), by_trace(agent)
    shared = current.keys() & previous.keys()
    added = current.keys() - previous.keys()
    removed = previous.keys() - current.keys()
    changed = {tid for tid in shared if fingerprint(current[tid]) != fingerprint(previous[tid])}
    rebound = {tid for tid in shared - changed if any(
        current[tid].get(k) != previous[tid].get(k) for k in ('job_id', 'review_id'))}
    groups = members(old, result)
    unknown = set(result.get('unassigned_ids', []))
    unresolved = {evidence_key(s) for s in old.get('samples', []) if s['id'] in unknown}
    pending = set(added | changed)
    incoming = {s['trace_id'] for s in agent.get('raw_sources', []) if s.get('pending')}
    before_raw = {s['trace_id'] for s in old.get('raw_sources', [])}
    after_raw = {s['trace_id'] for s in agent.get('raw_sources', [])}
    if mode == 'rebuild':
        pending = set(current)
    elif mode == 'regroup':
        if pending or removed or rebound or incoming or before_raw != after_raw:
            raise ValueError('版本证据已变化，请先更新共性问题。')
        selectable = {key: ids for key, (_, ids) in groups.items()}
        if unresolved:
            selectable['unassigned'] = unresolved
        if not keys or set(keys) - selectable.keys():
            raise ValueError('请选择当前版本中需要重新归组的问题。')
        pending.update(tid for key in keys for tid in selectable[key])
    else:
        pending.update(related([current[tid] for tid in (unresolved & current.keys()) - pending],
                               [current[tid] for tid in pending]))

    # A changed counterexample can invalidate a mechanism without changing a diagnosis.
    auxiliary = 'call_evidence' in agent

    def windows(source):
        if auxiliary and 'call_evidence' in source:
            return project(source['call_evidence'], source['samples'])
        return source.get('signals', [])

    before = {s['key']: s for s in windows(old)}
    after = {s['key']: s for s in windows(agent)}
    old_refs = {s['id']: t for t, s in previous.items()}
    new_refs = {s['id']: t for t, s in current.items()}
    reviews = {}
    controls = set()
    for key in before.keys() | after.keys():
        a, b = before.get(key, {}), after.get(key, {})
        past = {old_refs[i]: v for i, v in a.get('evidence', {}).items()}
        live = {new_refs[i]: v for i, v in b.get('evidence', {}).items()}
        if auxiliary:
            # Only an already merged group needs another common-mechanism check.
            # New or changed raw input is scheduled separately by discovery_raw.reuse.
            if past != live or a.get('counts') != b.get('counts'):
                controls.update(ref for _, ids in groups.values() if len(ids) > 1
                                for ref in ids if ref in current and (ref in past or ref in live))
            continue
        review = result.get('signal_reviews', {}).get(key)
        if not review or past != live or a.get('counts') != b.get('counts') or pending.intersection(live):
            controls.update((past.keys() | live.keys()) & current.keys())
        else:
            roles = {current[old_refs[i]]['id']: role for i, role in review['roles'].items()}
            reviews[key] = {**review, 'ids': list(b['evidence']), 'roles': roles}
    # Keep primary assignments stable for controls-only changes. The independent pass
    # below checks existing groups against changed controls without re-clustering them.
    # Remap E-numbers every time. Slot numbers are report-local and can change
    # when a trace is deleted, moves to another version or becomes eligible.
    stable = {tid: case['id'] for tid, case in current.items() if tid not in pending}
    prior = {'groups': [], 'tested': {}, 'unassigned_ids': []}
    if reviews:
        prior['signal_reviews'] = reviews
    catalog = []
    active_traces = incoming | {c['trace_id'] for c in current.values()}
    for key, (group, ids) in groups.items():
        kept = [stable[tid] for tid in ids if tid in stable]
        valid = [current[tid] for tid in ids if tid in current and tid not in changed]
        local_id = 'H' + str(len(catalog) + 1)
        if not valid:
            if changed.intersection(ids) or any(previous[t]['trace_id'] in active_traces for t in ids):
                catalog.append({'id': local_id, 'issue_key': key, 'label': group['label']})
            continue
        example = valid[0]
        catalog.append({'id': local_id, 'issue_key': key, 'label': group['label'],
                        'example': {'summary': clipped(example['summary'], 150),
                                    'quote': clipped(example['quote'], 90)},
                        **({'rationale': clipped(group['basis'], 140)} if group.get('basis') and len(valid) == len(ids) else {})})
        if kept:
            item = {**group, 'id': local_id, 'member_ids': kept, 'representative_ids': []}
            if len(kept) < len(ids):
                item.pop('basis', None)
                item.pop('verification', None)
                if len(kept) > 1:
                    controls.update(t for t in ids if t in stable)
            prior['groups'].append(item)
    for tid, ref in stable.items():
        if tid in unresolved:
            prior['unassigned_ids'].append(ref)
        prior['tested'][ref] = result.get('tested', {}).get(previous[tid]['id'], [])
    # Carry the explanation for a rejected individual observation when its
    # execution was retained. Local IDs may change when other traces move.
    for rejection in result.get('objections', []):
        if rejection.get('kind') != 'individual':
            continue
        old_ref, = rejection['ids']
        ref = stable.get(old_refs.get(old_ref))
        if ref in prior['unassigned_ids']:
            prior.setdefault('objections', []).append({
                **rejection, 'ids': [ref], 'roles': {ref: rejection['roles'][old_ref]}})
    # Recheck counterexamples when a raw source disappears or is superseded.
    if before_raw - after_raw or incoming:
        for g in prior['groups']:
            if (g.get('verification') or {}).get('kind') == 'behavior':
                controls.update(new_refs[i] for i in g['member_ids'])

    def ids_of(refs):
        return {t[0] if isinstance(t, tuple) else t for t in refs}

    before_ids = ids_of(previous) | before_raw
    after_ids = ids_of(current) | after_raw
    added_ids, removed_ids = after_ids - before_ids, before_ids - after_ids
    changed_ids = (ids_of(changed) | (before_raw ^ after_raw) | incoming) & before_ids & after_ids
    if mode == 'rebuild':
        digests = {s['trace_id']: s['digest'] for s in agent.get('raw_sources', [])}
        changed_ids -= {s['trace_id'] for s in old.get('raw_sources', []) if digests.get(s['trace_id']) == s['digest']}
    recheck = ids_of(pending) | incoming
    model = recheck | ids_of(controls)
    rebound_ids = ids_of(rebound)
    actions = {tid: ('added' if tid in added_ids else 'changed' if tid in changed_ids else 'recheck' if tid in recheck
                     else 'rebound' if tid in rebound_ids else 'retained') for tid in after_ids}
    stats = {'mode': mode, 'regroup_keys': keys, 'added': len(added_ids), 'changed': len(changed_ids),
             'removed': len(removed_ids), 'rebound': len(rebound_ids), 'retained': len(after_ids - recheck),
             'rechecked': len(recheck - added_ids - changed_ids), 'model_count': len(model),
             'control_count': len(model - recheck),
             'affected': len(added_ids | changed_ids | removed_ids | rebound_ids | model)}
    if 'raw_sources' in agent:
        diagnoses = {s['trace_id'] for s in agent['samples'] if s['source'] != 'raw'}
        long = [s['planned_windows'] for s in agent['raw_sources'] if s.get('pending') and 'planned_windows' in s]
        if long:
            stats.update(long_traces=len(long), planned_windows=sum(long))
        stats.update(raw_count=len(after_raw), raw_pending=len(incoming), diagnosis_count=len(diagnoses),
                     supplement_count=len(diagnoses & after_raw), supplement_pending=len(diagnoses & incoming))
    return stats, catalog, prior, actions


def differences(old, before, agent, after):
    """Diff by immutable issue and trace identities, never by label or local slot."""
    previous, current = members(old, before), members(agent, after)
    a, b = by_trace(old), by_trace(agent)
    changed = {tid for tid in a.keys() & b.keys() if fingerprint(a[tid]) != fingerprint(b[tid])}
    rows = []
    totals = defaultdict(int)
    for key in dict.fromkeys([*current, *previous]):
        first, ids = previous.get(key, ({}, []))
        last, new = current.get(key, ({}, []))
        left, right = set(ids), set(new)
        edits = changed & left & right
        if left == right and not edits and all(first.get(k) == last.get(k) for k in ('label', 'priority', 'basis')):
            continue
        kind = ('new' if not left else 'gone' if not right else 'promoted' if len(left) == 1 < len(right)
                else 'demoted' if len(left) > 1 == len(right) else 'updated')
        totals[kind] += 1
        rows.append({'key': key, 'label': (last or first)['label'], 'kind': kind,
                     'before': len(left), 'after': len(right), 'old_priority': first.get('priority'),
                     'priority': last.get('priority'), 'added': [b[t]['title'] for t in new if t not in left],
                     'removed': [a[t]['title'] for t in ids if t not in right],
                     'changed': [b[t]['title'] for t in new if t in edits]})
    return {'issues': rows, 'counts': dict(totals), 'unassigned_before': len(before.get('unassigned_ids', [])),
            'unassigned_after': len(after.get('unassigned_ids', []))}
