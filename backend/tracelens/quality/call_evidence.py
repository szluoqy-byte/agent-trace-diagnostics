"""Project recurrent calls onto cited steps. A call is never an additional issue member."""

from collections import defaultdict

from .observations import recurrences


def original_step(sample, data, load_input=None):
    """A diagnosis can use a compressed/renumbered projection. Require a literal original anchor."""
    quote = sample.get('quote', '').strip()
    if not quote:
        return None
    matches = [i for i, m in enumerate(data.get('messages', [])) if quote in m.get('content', '')]
    if len(matches) == 1:
        return matches[0]
    step = sample['step']
    if load_input and step in matches:
        # Repeated error text is ambiguous. Compare the complete projected message,
        # including call metadata, before relying on the same step number.
        captured = load_input().get('messages') or []
        if 0 <= step < len(captured) and captured[step]['content'] == data['messages'][step]['content']:
            return step
    return None


def collect(rows):
    """Only the selected release contributes. Keep aggregate facts, not request bodies or call identifiers."""
    result = defaultdict(list)
    for item in recurrences(rows):
        stats = item['current']
        counts = {k: stats[k] for k in ('count', 'calls', 'exposed', 'failed', 'succeeded', 'unknown', 'recovered')}
        for hit in stats['members']:
            by_step = defaultdict(list)
            for event in hit['events']:
                if event['step'] is not None:
                    by_step[event['step']].append(event)
            if not by_step:
                continue
            steps = [{'step': step, 'calls': len(events), 'recovered': sum(e['recovered'] for e in events),
                      'concurrent': sum(e['concurrent'] for e in events)}
                     for step, events in sorted(by_step.items())]
            result[hit['id']].append({'key': item['key'], 'label': item['label'], 'op': item['op'][:100],
                                      'counts': counts, 'steps': steps})
    return dict(result)


def focus(hints):
    """Bound the extraction context and give each type a chance before allocating more steps."""
    return [{'event': c['label'], 'op': c['op'][:60],
             'steps': [s['step'] for s in c['steps'][:6]], 'release': c['counts']} for c in hints[:4]]


def aligned(hints, sample):
    step = sample['step'] if sample['source'] == 'raw' else sample.get('original_step')
    if step is None:
        return
    for entry in hints.get(sample['trace_id'], ()):
        match = next((v for v in entry['steps'] if v['step'] == step), None)
        if match:
            yield entry, match


def project(hints, samples):
    """Map after extraction and fusion, never attach an entire execution's events to all its issues."""
    signals = {}
    for case in samples:
        for entry, event in aligned(hints, case):
            signal = signals.setdefault(entry['key'], {**{k: entry[k] for k in ('key', 'label', 'op', 'counts')},
                                                       'evidence': {}})
            signal['evidence'][case['id']] = {'events': [event]}
    return [signals[key] for key in sorted(signals)]


def context(hints, sample):
    """Plain strings keep grouping's exact-duplicate key hashable. Omit all storage-specific IDs."""
    facts = []
    for entry, event in aligned(hints, sample):
        stats = entry['counts']
        facts.append(f"{entry['op'][:48]} / {entry['label']} | calls={event['calls']}, "
                     f"later_returns={event['recovered']}, parallel={event['concurrent']}, "
                     f"release_hits={stats['count']}, succeeded={stats['succeeded']}, recovered={stats['recovered']}")
        if len(facts) == 2:
            break
    return ' / '.join(facts)


def for_issue(refs, signals, samples):
    """Separate issue members with matching steps from the wider release used as a comparison."""
    result = []
    for signal in signals:
        members = {}
        for ref in refs:
            if ref not in signal['evidence']:
                continue
            event, = signal['evidence'][ref]['events']
            members.setdefault(samples[ref]['trace_id'], {'ref': ref, **event})
        if members:
            result.append({'label': signal['label'], 'op': signal['op'], 'version': signal['counts'],
                           'members': list(members.values())})
    return sorted(result, key=lambda item: -len(item['members']))


def for_report(report):
    """Enrich the read-only detail without turning rule matches into groups or suggested fixes."""
    for agent in report['snapshot']['agents']:
        hints = agent.pop('call_evidence', None)
        if not hints:
            continue
        signals = project(hints, agent['samples'])
        samples = {s['id']: s for s in agent['samples']}
        for group in report['results'].get(agent['key'], {}).get('groups', []):
            data = for_issue(group['member_ids'], signals, samples)
            if data:
                group['call_evidence'] = data
