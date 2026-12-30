"""Freeze a bounded evidence record for every eligible trajectory of each Agent."""

from collections import Counter, defaultdict
from functools import partial
from hashlib import sha256
from itertools import zip_longest
import json

from tracelens.trajectories.snapshots import analysis_messages
from tracelens.diagnosis.evidence import step_references
from tracelens.diagnosis.lightweight import needs_explanation
from tracelens.diagnosis.review_policy import review_decision, review_reasons
from tracelens.diagnosis.synthesis import AGREEMENT_STATES, review_target


PROMPT_VERSION = 'agent-improvements-v5'
HUMAN = {'confirmed', 'modified'}


def clipped(value, limit):
    text = (value or '').strip()
    if len(text) <= limit:
        return text
    return text[:limit // 2] + '…' + text[-(limit // 2 - 1):]


def evidence_at_step(report, step, content):
    runs = report.get('engine_runs') or {}
    synthesis = report.get('synthesis') or {}
    sources = [synthesis] if synthesis.get('status') == 'completed' else []
    sources.append(report)
    sources.extend(run['report'] for run in runs.values() if run.get('status') == 'completed' and run.get('report'))
    for source in sources:
        for ref in step_references(source):
            quote = ref.get('quote')
            if (ref.get('step') == step and ref.get('original_matched') and isinstance(quote, str)
                    and quote.strip() and quote in content):
                return quote[:600]
    return None


def diagnosis_path(report, messages, step):
    """Keep only events grounded in this synthesis and the captured input."""
    synthesis = report.get('synthesis') or {}
    if synthesis.get('status') != 'completed' or synthesis.get('critical_step') != step:
        return ''
    diagnosis = synthesis.get('diagnosis') or {}
    if not isinstance(diagnosis, dict):
        return ''
    events = {}
    for item in diagnosis.get('causal_chain') or []:
        if not isinstance(item, dict):
            continue
        ref = item.get('evidence') or {}
        if not isinstance(ref, dict):
            continue
        index, quote = ref.get('step'), ref.get('quote')
        event = clipped(item.get('event'), 100)
        if (type(index) is int and 0 <= index < len(messages) and event and ref.get('original_matched')
                and isinstance(quote, str) and quote.strip() and quote in messages[index]['content']):
            events.setdefault(index, event)
    if step not in events:
        return ''
    indices = sorted(events, key=lambda i: abs(i-step))[:3]
    path = ' → '.join(f'#{i} {events[i]}' for i in events if i in indices)
    module = clipped(diagnosis.get('module'), 90)
    return f'{module} · {path}' if module else path


def collect_case(data, report, review, *, include_path=False, assessment=None):
    if not report or report.get('schema_version') != 2 or not report.get('attribution'):
        return 'missing_diagnosis', None
    decision = review.get('decision')
    if decision == 'rejected':
        return 'rejected', None
    messages = analysis_messages(data, report)
    human_conclusion = decision in HUMAN
    # Review warnings affect confidence, not admission. Verify the chosen step
    # against the actual diagnosis input even when every engine agrees.
    conclusion = review if human_conclusion else review_target(report, step_count=len(messages), outcome=data['outcome'])[0]
    step = conclusion.get('critical_step')
    if type(step) is not int or not 0 <= step < len(messages):
        return 'missing_step', None
    if not human_conclusion and needs_explanation(report):
        # A location alone is not a diagnosis. The separate raw trajectory path remains available.
        return 'missing_diagnosis', None
    content = messages[step]['content']
    quote = evidence_at_step(report, step, content)
    excerpt = not quote
    if excerpt and human_conclusion:
        quote = content.strip()[:600]
    if not quote:
        return 'missing_evidence', None
    agent = data.get('agent_identity')
    if not agent:
        return 'unknown_agent', None
    comparison = (report.get('comparison') or {}).get('state')
    if not human_conclusion:
        assessment = assessment or review_decision(report, data=data)
        report = assessment.project(report)
    if human_conclusion:
        source = decision
    elif assessment.issue not in (None, 'single'):
        source = 'ai_unsettled'
    elif comparison in AGREEMENT_STATES and not any(
        note.get('code') == 'shared_review' for note in (report.get('attribution_check') or {}).get('notes', [])
    ):
        # A verified correction is usable without treating the shared evidence as independent votes.
        source = 'ai_agreed'
    else:
        source = 'ai'
    context = diagnosis_path(report, messages, step) if include_path and not human_conclusion else ''
    return 'included', {
        **({'diagnosis_path': context} if context else {}),
        'source': source, 'quote_kind': 'step_excerpt' if excerpt else 'matched',
        'task_description': clipped(data.get('task_description'), 320),
        'outcome_deviation': clipped(data.get('outcome_deviation'), 480),
        'agent': agent, 'step': step, 'quote': quote,
        'summary': clipped(conclusion.get('summary'), 750),
        'category': (conclusion.get('category') or '')[:160],
    }


def sample_cases(cases, *, limit):
    # Within an issue, prefer distinct conclusions and avoid sending redundant quotes.
    distinct = defaultdict(list)
    variants = defaultdict(list)
    seen = defaultdict(set)
    for case in sorted(cases, key=lambda item: item['source'] not in HUMAN):
        # Different request IDs or parameters may change the quote on every trace.
        # First cover distinct conclusions, then quote variants, then exact repeats.
        identity = (case['category'], case['summary'], case['outcome_deviation'])
        quotes = seen[identity]
        if case['quote'] in quotes:
            continue
        buckets = distinct if not quotes else variants
        buckets[case['category']].append(case)
        quotes.add(case['quote'])
    samples = []
    for buckets in (distinct, variants):
        for batch in zip_longest(*buckets.values()):
            for case in batch:
                if case is not None:
                    samples.append(case)
                    if len(samples) == limit:
                        return samples
    return samples


def source_key(row):
    return tuple(row[k] for k in ('trace_id', 'job_id', 'status', 'mode', 'review_id'))


def source_version(keys):
    """Identify immutable attempts and review events, including unsampled failures."""
    digest = sha256()
    for key in keys:
        digest.update(json.dumps(key).encode())
    return digest.hexdigest()


def snapshot_for_rows(rows, goal, *, inventory=False, include_path=False, load_trace=None):
    """Freeze provenance separately from the bounded evidence sent to the model."""
    exclusions = Counter()
    groups = defaultdict(list)
    total = failed = 0
    sources, records = [], []
    for row in rows:
        total += 1
        record = {}
        if inventory:
            record = {k: row[k] for k in ('trace_id', 'title', 'job_id', 'review_id', 'task_id', 'task_name',
                                          'agent_name', 'outcome', 'earlier_review', 'using_previous')}
            record['agent_version'] = row['agent_version'] if 'agent_version' in row.keys() else ''
            # Keep excluded successes and unassessed rows with the right Agent during version selection.
            if 'agent_key' in row.keys() and row['agent_key']:
                record['agent_key'] = row['agent_key']
            records.append(record)
        if row['outcome'] != 'failed':
            if inventory:
                record['reason'] = 'succeeded' if row['outcome'] == 'succeeded' else 'unknown'
                exclusions[record['reason']] += 1
            continue
        failed += 1
        sources.append(source_key(row))
        if inventory and row['outdated']:
            state, case = 'business_outdated', None
        elif row['status'] != 'completed' or row['mode'] != 'live':
            state, case = 'missing_diagnosis', None
        else:
            data = json.loads(row['data'])
            data['outcome'] = row['outcome']
            report = json.loads(row['report'] or '{}')
            review = json.loads(row['review'] or '{}')
            loader = partial(load_trace, row['job_id']) if load_trace else None
            assessment = review_decision(report, data=data, load_trace=loader) if not review else None
            state, case = collect_case(data, report, review, include_path=include_path, assessment=assessment)
            # Keep the explanation in the UI snapshot, outside the model samples.
            if inventory and not review and (reasons := review_reasons(report, assessment=assessment)):
                record['review_reasons'] = reasons
        if case is None:
            record['reason'] = state
            exclusions[state] += 1
            continue
        identity = case['agent']
        if inventory:
            record.update({k: case[k] for k in ('source', 'step', 'summary', 'outcome_deviation')})
            record['agent_key'] = identity['key']
        groups[identity['key']].append({**case, 'trace_id': row['trace_id'], 'title': row['title'],
                                        'job_id': row['job_id'], 'review_id': row['review_id']})

    return {
        'version': PROMPT_VERSION, 'source_version': source_version(sources), 'goal': (goal or '')[:1000],
        'total': total, 'failed': failed, **({'records': records} if inventory else {}),
        'included': sum(map(len, groups.values())), 'exclusions': dict(exclusions),
        'agents': [{'key': key, 'agent': cases[0]['agent'], 'count': len(cases),
                    'human': sum(case['source'] in HUMAN for case in cases),
                    'samples': [dict(case, id=f'E{i}') for i, case in enumerate(cases, 1)]}
                   for key, cases in sorted(groups.items(), key=lambda group: (-len(group[1]), group[0]))],
    }
