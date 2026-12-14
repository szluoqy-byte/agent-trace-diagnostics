"""Freeze bounded, independently verifiable cases for each task Agent."""

from collections import Counter, defaultdict
from hashlib import sha256
from itertools import zip_longest
import json

from tracelens.diagnosis.gdeclaw_input import analysis_messages
from tracelens.diagnosis.review_policy import AGREEMENT_STATES, UNSETTLED_STATES
from tracelens.diagnosis.synthesis import review_target


SAMPLES_PER_AGENT = 12
PROMPT_VERSION = 'agent-improvements-v4'
HUMAN = {'confirmed', 'modified'}


def clipped(value, limit):
    text = (value or '').strip()
    if len(text) <= limit:
        return text
    return text[:limit // 2] + '…' + text[-(limit // 2 - 1):]


def evidence_at_step(report, step, content):
    runs = report.get('engine_runs') or {}
    sources = [report.get('synthesis') or {}, report, *(run['report'] for run in runs.values()
               if run.get('status') == 'completed' and run.get('report'))]
    for source in sources:
        refs = list(source.get('evidence') or [])
        refs.extend(trigger['commitment'] for trigger in source.get('triggers', []) if trigger.get('commitment'))
        refs.extend(ref for item in source.get('instances', []) for ref in item.get('lifecycle_evidence', []))
        for ref in refs:
            quote = ref.get('quote')
            if ref.get('step') == step and ref.get('original_matched') and quote and quote.strip() and quote in content:
                return quote[:600]
    return None


def collect_case(data, report, review):
    if not report or report.get('schema_version') != 2 or not report.get('attribution'):
        return 'missing_diagnosis', None
    decision = review.get('decision')
    if decision == 'rejected':
        return 'rejected', None
    messages = analysis_messages(data, report)
    human_conclusion = decision in HUMAN
    conclusion = review if human_conclusion else review_target(report, step_count=len(messages), outcome=data['outcome'])[0]
    step = conclusion.get('critical_step')
    if type(step) is not int or not 0 <= step < len(messages):
        return 'missing_step', None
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
    if human_conclusion:
        source = decision
    elif comparison in AGREEMENT_STATES:
        source = 'ai_agreed'
    elif comparison in UNSETTLED_STATES:
        source = 'ai_unsettled'
    else:
        source = 'ai'
    return 'included', {
        'source': source, 'quote_kind': 'step_excerpt' if excerpt else 'matched',
        'task_description': clipped(data.get('task_description'), 320),
        'outcome_deviation': clipped(data.get('outcome_deviation'), 480),
        'agent': agent, 'step': step, 'quote': quote,
        'summary': clipped(conclusion.get('summary'), 750),
        'category': (conclusion.get('category') or '')[:160],
    }


def sample_cases(cases):
    # Cover distinct evidence before duplicates. A category may be empty for all engines.
    distinct = defaultdict(list)
    variants = defaultdict(list)
    repeats = defaultdict(list)
    seen = defaultdict(set)
    for case in sorted(cases, key=lambda item: item['source'] not in HUMAN):
        # Different request IDs or parameters may change the quote on every trace.
        # First cover distinct conclusions, then quote variants, then exact repeats.
        identity = (case['category'], case['summary'], case['outcome_deviation'])
        quotes = seen[identity]
        buckets = distinct if not quotes else repeats if case['quote'] in quotes else variants
        buckets[case['category']].append(case)
        quotes.add(case['quote'])
    samples = []
    for buckets in (distinct, variants, repeats):
        for batch in zip_longest(*buckets.values()):
            for case in batch:
                if case is not None:
                    samples.append({**case, 'id': f'E{len(samples) + 1}'})
                    if len(samples) == SAMPLES_PER_AGENT:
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


def snapshot_for_rows(rows, goal, *, inventory=False):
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
            state, case = collect_case(data, json.loads(row['report'] or '{}'), json.loads(row['review'] or '{}'))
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
                    'human': sum(case['source'] in HUMAN for case in cases), 'samples': sample_cases(cases)}
                   for key, cases in sorted(groups.items(), key=lambda group: (-len(group[1]), group[0]))],
    }
