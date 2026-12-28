"""Execution evidence, independent of business labels, diagnoses and model inference."""

import json
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from hashlib import sha256

from tracelens.trajectories.execution_model import execution_trace

CHECKS = {
    'empty': '核对请求是否允许空结果，以及后续步骤有没有补齐所需信息。',
    'repeat': '对照调用参数、返回和轮询约定，确认重复是否必要、是否有退出条件。',
    'policy': '先核实是否符合策略，再检查中止后的说明和替代交付。命中策略不代表误拦截。',
    'error': '对照失败调用与后续返回，检查重试、降级或其他路径是否完成交付。',
}
_TERMINAL = {'', 'error', 'failed', 'failure', 'aborted', 'abort', 'cancelled', 'canceled', 'unknown', 'true', 'false'}
_SUCCESS = {'0', 'ok', 'success', 'succeeded', 'completed', 'status_code_ok', '200'}
_KINDS = {'chat': '模型', 'text_completion': '模型', 'generate_content': '模型', 'llm': '模型',
          'execute_tool': '工具', 'tool': '工具', 'invoke_agent': 'Agent', 'agent': 'Agent', 'api': '接口'}


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:24]


def _body(value):
    if isinstance(value, str) and value.lstrip().startswith(('{', '[')):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            pass
    return value


def _error(value):
    # Do not include raw bodies, stack traces, user text or arbitrary identifiers in a report.
    value = _body(value)
    for _ in range(3):
        if isinstance(value, dict):
            value = value.get('error') or value.get('message') or value.get('type') or value.get('code') or ''
    line = str(value or '').replace('\\n', '\n').split('\n')[0][:500].strip()
    if line.lower() in _TERMINAL:
        return None
    match = re.search(r'\b[a-zA-Z]\w{1,48}(?:Exception|Error)\b', line)
    tag = match[0] if match else ''
    for pattern, label in (
        (r'rate.?limit|too many requests|\b429\b|限流|频率超限', '请求受限'),
        (r'(?:stream|sse|流式).*(?:abort|interrupt|中断)', '流式读取中断'),
        (r'\btimeout\b|timed out|超时', '超时'),
        (r'broken pipe', '管道断开'),
        (r'connection reset', '连接重置'),
    ):
        if re.search(pattern, line, re.I):
            marker = re.search(r'\[(?:sse|stream|http|rpc)[\w.-]{0,24}\]\s*(?:abort|interrupt|error)\b', line, re.I)
            return label, (tag or label).casefold(), tag or (marker[0] if marker else label)
    signature = re.sub(r'\b(?:0x[\da-f]+|[a-f\d-]{8,}|\d{4,})\b', '*', line.casefold())
    return (tag or '调用报错'), (tag or signature).casefold(), tag or 'error'


def _clock(span, field):
    # For a relative clock compare offsets within this execution only.
    value = getattr(span, field + '_time_unix_nano')
    if value is not None:
        return value
    offset = span.as_call().get(field + '_offset_us')
    return offset * 1000 if type(offset) in (int, float) else None


def _facts(trace):
    steps = {}
    for edge in trace.step_sources:
        if edge.primary or edge.span_id not in steps:
            steps[edge.span_id] = edge.step
    for span in trace.spans:
        call, attrs = span.as_call(), span.attributes
        kind = _KINDS.get(str(span.operation or call.get('kind')).lower())
        if not kind:
            continue
        name = attrs.get('gen_ai.tool.name') if kind == '工具' else attrs.get('gen_ai.agent.name')
        component = str(name or span.name).partition('?')[0].strip()
        op = kind if kind == '模型' else f'{kind} · {component}'
        output = span.output
        # An empty index projection of an archived body is not an empty tool receipt.
        if call.get('has_output') and output == {}:
            output = None
        finish = call.get('finish_reason') or attrs.get('gen_ai.response.finish_reasons') or ''
        if isinstance(finish, list):
            finish = finish[0] if finish else ''
        status = str(span.status.get('code', '')).casefold()
        error = attrs.get('error') or attrs.get('error.type') or call.get('deepagent_error')
        if isinstance(output, dict):
            error = error or output.get('error')
        if trace.source.format == 'otel_genai' and status == '1':
            status = 'ok'
        if status in ('error', 'failed', 'status_code_error', '2'):
            error = error or span.status.get('message') or True
        yield dict(id=span.span_id, parent=span.parent_span_id, step=steps.get(span.span_id), op=op, kind=kind,
                   start=_clock(span, 'start'), end=_clock(span, 'end'), finish=str(finish).lower(),
                   status=status, error=error, request=span.input, result=output)


def _messages(data):
    # Portable chat archives sometimes only retain the tool receipt and its call ID.
    calls = {}
    for step, msg in enumerate(data.get('messages') or []):
        if not isinstance(msg, dict):
            continue
        if msg.get('role') == 'assistant':
            for c in msg.get('tool_calls') or ():
                if isinstance(c, dict) and c.get('id') and isinstance(c.get('function'), dict):
                    calls[str(c['id'])] = c['function']
        if msg.get('role') != 'tool':
            continue
        call = calls.get(str(msg.get('tool_call_id')), {})
        name = call.get('name') or msg.get('name')
        if name:
            value = _body(msg.get('content'))
            error = value.get('error') if isinstance(value, dict) else None
            yield dict(id=str(step), parent=None, step=step, op=f'工具 · {name}', kind='工具',
                       start=None, end=None, finish='', status=str(msg.get('status', '')).lower(),
                       error=error, request=_body(call.get('arguments')), result=value)


def _empty(value):
    return value in ('', {}, []) or isinstance(value, str) and not value.strip()


def _event(c):
    if c['error']:
        detail = _error(c['error'])
        if detail:
            return 'error', *detail
    if re.search(r'(?:^|[._-])(?:filter|filtered|guard|safety|block|blocked|policy)(?:$|[._-])', c['finish']):
        marker = c['finish'] if re.fullmatch(r'[a-z][a-z_.-]{1,58}', c['finish']) else 'policy'
        return 'policy', '策略限制', c['finish'], marker
    if c['kind'] == '工具' and c['status'] in _SUCCESS and _empty(c['result']):
        return 'empty', '成功返回空结果', 'empty', 'empty'
    return None


def _exit(span):
    if not span:
        return ''
    finish = str(span.as_call().get('finish_reason') or span.status.get('code') or '')
    return finish[:48] if re.fullmatch(r'[\w -]+', finish) else ''


def profile(data, trace=None):
    """Keep only locators and facts. Call bodies and argument fingerprints never leave this function."""
    try:
        trace = trace or execution_trace(data, hydrate=False)
        calls = list(_facts(trace)) if trace.spans else list(_messages(data))
    except (LookupError, ValueError, TypeError):
        return {'ops': set(), 'events': {}}
    spans = {s.span_id: s for s in trace.spans}
    ops, events, batches = set(), {}, defaultdict(list)
    by_operation = defaultdict(list)
    for c in calls:
        c['event'] = _event(c)
        c['request'] = _digest(c['request']) if c['request'] is not None and not _empty(c['request']) else None
        c['returned'] = (not c['event'] and not c['error'] and c['status'] in _SUCCESS
                         and c['result'] is not None and not _empty(c['result'])
                         and c['finish'] not in ('aborted', 'error', 'cancelled', 'failed'))
        c['result'] = _digest(c['result']) if c['result'] is not None else None
        ops.add(c['op'])
        batches[c['op'], c['parent']].append(c)
        by_operation[c['op']].append(c)

    # Suppress a propagated copy on a parent invocation (including agent -> model).
    propagated = set()
    for c in calls:
        if c['event'] and c['parent']:
            seen = {c['id']}
            parent = c['parent']
            while parent in spans and parent not in seen:
                propagated.add((parent, c['event'][0]))
                seen.add(parent)
                parent = spans[parent].parent_span_id

    def save(c, event, later=None, concurrent=False):
        family, label, reason, marker = event
        if (c['id'], family) in propagated:
            return
        key = 'event-' + _digest([c['op'], family, reason])
        group = events.setdefault(key, dict(key=key, op=c['op'], label=label, family=family, calls=[]))
        parent = spans.get(c['parent'])
        group['calls'].append(dict(step=c['step'], marker=marker, span_id=c['id'] if c['id'] in spans else None,
                                   parent_exit=_exit(parent), parent_step=parent_steps.get(c['parent']),
                                   concurrent=concurrent, recovered=later is not None,
                                   return_step=later and later['step']))

    parent_steps = {e.span_id: e.step for e in trace.step_sources if e.primary}
    # Index intervals by operation. A sibling may run concurrently under another
    # parent, but only a matching request in the same parent can count as a retry.
    overlaps = {}
    for op, siblings in by_operation.items():
        valid = [c for c in siblings if c['start'] is not None and c['end'] is not None and c['end'] > c['start']]
        overlaps[op] = sorted(c['start'] for c in valid), sorted(c['end'] for c in valid)
    for batch in batches.values():
        batch.sort(key=lambda x: (x['start'] is None, x['start'] or 0, x['step'] or 0))
        returns = defaultdict(list)
        for call in batch:
            if (call['returned'] and call['request'] and call['start'] is not None
                    and call['end'] is not None and call['end'] >= call['start']):
                returns[call['request']].append(call)
        run = []
        for call in batch:
            start, end = call['start'], call['end']
            if call['event']:
                recovered, concurrent = None, False
                if start is not None and end is not None and end >= start:
                    starts, ends = overlaps[call['op']]
                    concurrent = end > start and bisect_left(starts, end) - bisect_right(ends, start) > 1
                    retries = returns.get(call['request'], [])
                    index = bisect_left(retries, max(end, start + 1), key=lambda c: c['start'])
                    if index < len(retries):
                        recovered = retries[index]
                save(call, call['event'], recovered, concurrent)
            if call['kind'] != '工具' or not call['returned'] or not call['request']:
                run = []
                continue
            if run and (start is None or run[-1]['end'] is None or start < run[-1]['end']
                        or any(call[k] != run[-1][k] for k in ('request', 'result'))):
                run = []
            run.append(call)
            if len(run) >= 3:
                for item in (run if len(run) == 3 else [call]):
                    save(item, ('repeat', '连续同参同返回', 'repeat', 'repeat'))
    return {'ops': ops, 'events': events}


def _summary(rows, key, op):
    hits, exposed, members = Counter(), Counter(), []
    calls = recovered = 0
    for row in rows:
        capture = row['_profile']
        if op not in capture['ops']:
            continue
        outcome = row['outcome']
        exposed[outcome] += 1
        if key not in capture['events']:
            continue
        events = capture['events'][key]['calls']
        hits[outcome] += 1
        calls += len(events)
        # Each occurrence needs a subsequent matching return. Never infer business recovery.
        restored = all(e['recovered'] for e in events)
        recovered += int(restored)
        members.append({'id': row['id'], 'count': len(events), 'events': events, 'recovered': restored})
    known = hits['failed'] + hits['succeeded']
    return {'members': members, 'count': len(members), 'calls': calls, 'exposed': sum(exposed.values()),
            'failed': hits['failed'], 'succeeded': hits['succeeded'], 'unknown': hits['unknown'],
            'exposed_failed': exposed['failed'], 'exposed_succeeded': exposed['succeeded'],
            'failure_rate': round(100 * hits['failed'] / known, 1) if known else None, 'recovered': recovered}


def recurrences(current, previous=None, followed=None):
    """At least two executions in ONE release. Never pool releases or count retries as members."""
    followed = followed or {}
    catalog = dict(followed)
    for rows in (previous or [], current):
        counts = Counter(k for row in rows for k in row['_profile']['events'])
        for row in rows:
            for key, item in row['_profile']['events'].items():
                if counts[key] >= 2 or key in catalog:
                    catalog[key] = {k: item[k] for k in ('key', 'op', 'label', 'family')}
    result = []
    for key, item in catalog.items():
        result.append({**item, 'check': CHECKS[item['family']], 'followed': key in followed,
                       'current': _summary(current, key, item['op']),
                       'baseline': _summary(previous, key, item['op']) if previous is not None else None})
    return sorted(result, key=lambda v: (not v['followed'], -v['current']['count'], v['key']))


def candidates(rows, agent):
    """Send model-safe windows only for events overlapping multiple eligible diagnoses."""
    by_trace = {s['trace_id']: s for s in agent['samples'] if s.get('source') != 'raw'}
    result = []
    for item in recurrences(rows):
        cur = item['current']
        evidence = {}
        for hit in cur['members']:
            case = by_trace.get(hit['id'])
            if not case:
                continue
            steps = {case['step'], *(int(n) for n in re.findall(r'#(\d{1,7})\b', case.get('diagnosis_path', '')))}
            calls = hit['events']
            windows = []
            for call in calls:
                if call['step'] is None:
                    continue
                window = {k: v for k, v in call.items() if k != 'span_id' and v is not None}
                window['aligned'] = call['step'] in steps or call['parent_step'] in steps
                windows.append(window)
            if windows:
                windows.sort(key=lambda x: (not x['aligned'], x['step']))
                evidence[case['id']] = {'count': len(calls), 'events': windows[:8]}
        if len(evidence) >= 2:
            result.append({'key': item['key'], 'op': item['op'], 'label': item['label'],
                           'counts': {k: v for k, v in cur.items() if k != 'members'}, 'evidence': evidence})
    return result
