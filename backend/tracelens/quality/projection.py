"""Project an execution into a small, source-labelled record. No model requests."""

from hashlib import sha256

from tracelens.diagnosis.review_policy import review_decision, review_reasons
from tracelens.diagnosis.synthesis import review_target
from tracelens.trajectories.execution_model import execution_trace
from tracelens.trajectories.snapshots import analysis_messages
from tracelens.workflows.discovery.incremental import fingerprint
from tracelens.workflows.discovery.scope import HUMAN, clipped, collect_case

from .observations import profile
from .standards import agent_key


def _fingerprint(text):
    normalized = ' '.join(text.split())
    return sha256(normalized.encode()).hexdigest() if normalized else None


def _count(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isdecimal() and len(value) <= 15:
        return int(value)
    return None


def _tokens(attrs):
    total = _count(attrs.get('gen_ai.usage.total_tokens'))
    if total is not None:
        return total
    counts = [_count(attrs.get('gen_ai.usage.' + field + '_tokens')) for field in ('input', 'output')]
    return sum(counts) if None not in counts else None


def performance(data, report, *, observations=None):
    """Use captured calls only. Model costs of running workbench analyses are unrelated."""
    metrics = {}
    quality = report.get('process_quality') or {}
    for dimension in ('efficiency', 'recovery'):
        measure = quality.get(dimension) or {}
        if measure.get('status') == 'completed' and measure.get('score') is not None:
            metrics[dimension] = round(100 * measure['score'], 2)
    try:
        trace = execution_trace(data, hydrate=False)
        spans = trace.spans
        if observations is not None:
            observations.update(profile(data, trace))
    except (ValueError, TypeError, KeyError, LookupError):
        # Historical imports may no longer have an installed source adapter.
        return metrics
    if not spans:
        return metrics
    times = [(s.start_time_unix_nano, s.end_time_unix_nano) for s in spans]
    if all(a is not None and b is not None and a <= b for a, b in times):
        metrics['duration_ms'] = round((max(b for _, b in times) - min(a for a, _ in times)) / 1_000_000, 1)
    llm, tools = {}, set()
    for span in spans:
        kind = str(span.as_call().get('kind', '')).lower()
        if span.operation == 'execute_tool' or kind in ('tool', 'execute_tool'):
            tools.add(span.span_id)
        if span.operation in ('chat', 'text_completion', 'generate_content') or kind in ('llm', 'chat'):
            llm[span.span_id] = _tokens(span.attributes)
    if llm or tools:
        metrics['tools'] = len(tools)
    if llm and None not in llm.values():
        metrics['tokens'] = sum(llm.values())
    return metrics


def project(trace_id, data, *, inspection, inspection_id, report, decision, job_id, diagnosis, input_format,
            inspection_decision=None):
    identity = data.get('agent_identity') or {}
    assessment = inspection.get('assessment') or {}
    outcome = data.get('outcome', 'unknown')
    text = data.get('task_description') or ''
    case_id = (data.get('annotation') or {}).get('case_id')
    if not isinstance(case_id, (str, int)) or isinstance(case_id, bool):
        case_id = None
    case = str(case_id).strip() if case_id is not None else ''
    review = decision.get('decision')
    valid = bool(report.get('attribution')) and outcome == 'failed' and review != 'rejected'
    concluded = {}
    warning = report.get('attribution_check') or {}
    if valid:
        concluded = (decision if review in HUMAN else
                     review_target(report, step_count=len(analysis_messages(data, report)), outcome=outcome)[0])
    diagnosis_review = review_decision(report, data=data) if valid and review not in HUMAN else None
    notes = review_reasons(report, assessment=diagnosis_review) if diagnosis_review else []
    evidence = collect_case(data, report, decision, assessment=diagnosis_review, include_path=True)[1] if valid else None
    observations = {'ops': set(), 'events': {}}
    row = {
        'id': trace_id, 'title': clipped(data.get('title'), 250), 'agent': agent_key(identity),
        'agent_version': data.get('agent_version', ''), 'agent_name': identity.get('name') or '未识别 Agent', 'input_format': input_format,
        'case_key': _fingerprint(case), 'task_key': _fingerprint(data.get('task_id') or ''),
        'goal_key': _fingerprint(text), 'goal': clipped(text or assessment.get('goal'), 360),
        'outcome': outcome, 'analysis': clipped(data.get('outcome_deviation') or data.get('business_analysis'), 600),
        'business_revision': data.get('business_revision', 0), 'linear_error': clipped(data.get('linear_error'), 200),
        'inspection_id': inspection_id, 'suggestion': assessment.get('outcome'), 'inspection_decision': inspection_decision,
        'conflict': bool(assessment.get('conflict')) and inspection_decision not in ('adopted', 'modified'),
        'finding': clipped(assessment.get('finding') or inspection.get('summary'), 360),
        'actual': clipped(assessment.get('actual'), 300), 'missing': clipped(assessment.get('missing'), 250),
        'job_id': job_id, 'diagnosis': diagnosis, 'decision': review,
        'conclusion_source': '人工结论' if review in HUMAN else '诊断建议',
        'category': clipped(concluded.get('category'), 120), 'summary': clipped(concluded.get('summary'), 480),
        'step': concluded.get('critical_step'), 'notes': notes, 'layer': warning.get('layer') if valid else None,
        'eligible': evidence is not None, 'evidence_digest': fingerprint(evidence) if evidence else None,
        'metrics': performance(data, report, observations=observations), '_profile': observations,
        'covered': bool(inspection or valid or report.get('process_quality')),
    }
    # Only a published discovery can supply a primary issue.
    row['issues'] = []
    return row
